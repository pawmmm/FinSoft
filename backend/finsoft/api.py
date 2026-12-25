"""The HTTP app: the API and the built web app, configured from ``config.Config``."""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import config as configuration
from .books.api import install as install_books
from .accounting.service import AccountingService
from .books.service import BooksService
from .connections.api import install as install_connections
from .connections.service import ConnectionsService
from .feeds.engine import FeedEngine
from .feeds.history import start_history
from .feeds.plaid.feed import BankFeed
from .feeds.plaid.routes import install as install_banks
from .feeds.kraken.feed import ExchangeFeed
from .feeds.kraken.routes import install as install_exchanges
from .feeds.prices import PriceFeed
from .feeds.questions import QuestionsService
from .feeds.routes import install as install_feeds
from .feeds.scheduler import Scheduler
from .feeds.signals import ChangeCheck
from .ingestion.api import install as install_ingestion
from .ingestion.credentials import Credentials
from .ingestion.repository import IngestionRepository
from .ingestion.service import IngestionService
from .ledger import store
from .ledger.read import LedgerFile, LedgerUnavailable, settings as ledger_settings
from .ledger.routes import install as install_ledger
from .ledger.store import Editor
from .evidence import EvidenceStore
from .mcp import routes as mcp_routes
from .property.routes import install as install_property
from .property.service import PropertyService
from .documents.routes import install as install_documents
from .documents.service import DocumentsService
from .payees.routes import install as install_payees
from .payees.service import PayeesService
from .suggest.routes import install as install_suggestions
from .suggest.service import SuggestionService
from .purchases.routes import install as install_purchases
from .purchases.service import PurchasesService
from .mcp import server as mcp_server
from .security.auth import install as install_auth
from .setup.routes import install as install_setup
from .setup.service import SetupService
from .security.secrets import open_secrets
from .security.users import Users

VERSION = "0.4.0"


def default_data_dir():
    return configuration.load().data_dir


def migrate_ledger(path):
    """Apply pending ledger migrations (a missing ledger is left alone: ``finsoft ledger init`` creates it)."""
    if not Path(path).exists():
        return None
    db = store.connect(path)
    try:
        return store.migrate(db)
    finally:
        db.close()


def feed_parts(config, ingestion, price_transport=None, secrets=None, plaid_transport=None, exchange_transport=None):
    """The feed engines (crypto: new accounts start a full-history sync; banks and cards through Plaid) and the
    schedule that runs them."""
    def new_account(account_id, network, address):
        name = account_id
        db = store.connect(config.ledger_path, readonly=True)
        try:
            name = db.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()[0]
        finally:
            db.close()
        start_history(ingestion, name, network, address)
    engine = FeedEngine(config.ledger_path, config.ingestion_path, on_new_account=new_account)
    checks = ChangeCheck(engine, ingestion, transport=price_transport)
    banks = BankFeed(config.ledger_path, secrets.app if secrets else None, plaid_transport)
    exchanges = ExchangeFeed(config.ledger_path, secrets.app if secrets else None, exchange_transport, ingestion_path=config.ingestion_path)
    scheduler = Scheduler(config.ledger_path, engine, PriceFeed(config.ledger_path, price_transport), ingestion, checks=checks,
                          banks=banks, exchanges=exchanges)
    ingestion.on_finished = scheduler.wake           # a sync job is over: classify what it brought
    return engine, scheduler


class WakeAfterChanges:
    """Wakes the feed once a request that may have changed the books is fully answered (also an agent's, over MCP)."""

    def __init__(self, app, wake):
        self.app, self.wake = app, wake

    async def __call__(self, scope, receive, send):
        try:
            await self.app(scope, receive, send)
        finally:
            if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
                self.wake()


def create_app(data_dir=None, static_dir=None, *, config=None, ledger_path=None, ingestion_database=None,
               credentials=None, http_transport=None, run_worker=None, secrets=None, price_transport=None,
               plaid_transport=None, exchange_transport=None, openai_transport=None):
    """``config``: a ``config.Config`` (default: the environment); the keyword arguments override it.
    ``secrets``: a ``security.secrets.Secrets`` (default: the configured stores)."""
    config = (config or configuration.load()).with_overrides(
        data_dir=data_dir, ledger_path=ledger_path and Path(ledger_path),
        ingestion_path=ingestion_database and Path(ingestion_database),
        worker=None if run_worker is None else ("embedded" if run_worker else "off"))
    project = Path(__file__).resolve().parents[2]
    secrets = secrets or open_secrets(config)
    schema_version = migrate_ledger(config.ledger_path)
    ledger = LedgerFile(config.ledger_path)
    books = BooksService(ledger)
    ingestion = IngestionService(IngestionRepository(config.ingestion_path),
                                 credentials or Credentials(secrets.app), http_transport)
    embedded = config.worker == "embedded"
    engine, scheduler = feed_parts(config, ingestion, price_transport, secrets, plaid_transport, exchange_transport)
    suggestions = SuggestionService(config.ledger_path, secrets.app if secrets else None, openai_transport)
    if scheduler.banks is not None:
        scheduler.banks.suggester = suggestions
    editor = Editor(config.ledger_path)
    evidence = EvidenceStore(config.data_dir)
    property_values = PropertyService(config.ledger_path, evidence)
    purchases = PurchasesService(config.ledger_path, evidence, banks=scheduler.banks)
    accounting = AccountingService(config.ledger_path)
    documents = DocumentsService(config.ledger_path, accounting)
    payees = PayeesService(config.ledger_path)
    questions = QuestionsService(ledger, engine, scheduler.banks, property_values, purchases)
    mcp, mcp_app, grants = mcp_server.build(config, books, property_values=property_values, purchases=purchases,
                                            accounting=accounting, questions=questions, engine=engine,
                                            documents=documents, payees=payees, banks=scheduler.banks)

    @asynccontextmanager
    async def lifespan(app):
        if embedded:
            ingestion.start(wait=True)
            scheduler.start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            if embedded:
                scheduler.stop()
                ingestion.stop()

    app = FastAPI(title="FinSoft", version=VERSION, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.ingestion, app.state.config, app.state.scheduler = ingestion, config, scheduler
    app.add_middleware(mcp_server.Dispatch, mcp_app=mcp_app)          # inside the host check: /mcp and OAuth
    app.add_middleware(WakeAfterChanges, wake=scheduler.wake)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=config.hosts())

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self' https://cdn.plaid.com; "
                                                          "frame-src https://cdn.plaid.com; connect-src 'self' https://*.plaid.com; "
                                                          "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; "
                                                          "base-uri 'self'")  # Plaid Link: its script and frame only
        if config.public_https:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(LedgerUnavailable)
    async def no_ledger(request, error):
        return JSONResponse({"detail": "This installation is not set up yet: open FinSoft in the browser, or run finsoft setup."},
                            status_code=503)

    @app.get("/api/v1/health")
    def health():
        nonlocal schema_version
        if schema_version is None:                   # created since the start, by set-up
            schema_version = migrate_ledger(config.ledger_path)
        return {"status": "ok", "version": VERSION, "ledger": config.ledger_path.exists(),
                "ledger_schema_version": schema_version, "worker": ingestion.worker_status if embedded else "separate"}

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        # Do not reflect accidentally pasted secrets or request bodies in errors.
        return JSONResponse({'detail': 'Invalid request fields. Check the labelled inputs.',
                             'fields': ['.'.join(map(str, entry['loc'])) for entry in error.errors()]}, status_code=422)

    install_auth(app, config, Users(config.ledger_path), secrets.app)
    install_ingestion(app, ingestion)
    install_setup(app, SetupService(config.ledger_path, after=scheduler.wake))
    install_ledger(app, ledger, editor, after_catch_all=scheduler.banks.classify if scheduler.banks else None)
    install_books(app, books)
    install_feeds(app, ledger, engine, scheduler if embedded else None, editor, scheduler.checks, scheduler.banks, property_values, purchases)
    install_banks(app, scheduler.banks)
    install_suggestions(app, suggestions)
    install_exchanges(app, scheduler.exchanges)
    mcp_routes.install(app, grants, books, config)
    install_purchases(app, purchases, books)
    install_documents(app, documents, books)
    install_payees(app, payees, books)
    install_property(app, property_values, books)
    install_connections(app, ConnectionsService(ingestion.repository, ledger, books, ingestion.credentials,
                                                lambda: ledger_settings(ledger, "price_keys"), secrets.tool,
                                                on_key=ingestion.resume_waiting))
    static = Path(static_dir or project / "frontend" / "dist").resolve()
    if (static / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def browser(path: str):
        if path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API route not found")
        index = static / "index.html"
        if not index.exists():
            raise HTTPException(status_code=503, detail="Browser build missing. Run npm --prefix frontend run build.")
        return FileResponse(index)

    return app
