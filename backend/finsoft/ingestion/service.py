from datetime import date, datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .credentials import Credentials, validate_secret
from .domain import CREDENTIAL_PROVIDERS, PUBLIC_PROVIDERS, IngestionError, LIMITATIONS, NETWORKS, Preparation, now, streams_for
from .configuration import CONFIGS
from .providers import InfuraAdapter
from .transport import ProviderTransport
from .pacing import INFURA_CREDITS_PER_SECOND, infura_credits


class CredentialInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=100)
    # Additional credentials can be prepared before their worker adapters exist.
    provider: Literal['blockchair', 'cryptoapis', 'getblock', 'publicnode', 'blockscout_pro']


class InfuraConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    network: str
    scope: Literal['wallet', 'transactions'] = 'wallet'
    address: str | None = Field(default=None, pattern=r'^0x[0-9a-fA-F]{40}$')
    parent_source_id: str | None = Field(default=None, min_length=36, max_length=36)
    from_block: int = Field(default=0, ge=0, le=2**53-1, strict=True)
    native_history: Literal['disabled', 'traces', 'blocks', 'protocol_logs', 'nonce'] = 'disabled'
    indexed_history: bool = Field(default=False, strict=True)

    @field_validator('network')
    @classmethod
    def mainnet(cls, value):
        if value not in NETWORKS:
            raise ValueError('Choose a supported mainnet')
        return value

    @field_validator('address')
    @classmethod
    def normalize(cls, value):
        return value.lower() if value is not None else value

    @model_validator(mode='after')
    def source_scope(self):
        if self.scope == 'wallet':
            if self.address is None or self.parent_source_id is not None:
                raise ValueError('A wallet source requires its public address')
        elif (self.address is not None or self.parent_source_id is None
              or self.native_history != 'disabled' or self.indexed_history):
            raise ValueError('A transaction reference set requires a parent source and has no owned address or address scan')
        return self


class SourceInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=1, max_length=100)
    provider: Literal['infura', 'evm_public', 'solana', 'tezos', 'utxo', 'blockchair', 'cryptoapis', 'cardano', 'algorand', 'cosmos', 'thorchain', 'hyperliquid']
    owner_id: str | None = Field(default=None, max_length=36)
    credential_id: str | None = Field(default=None, max_length=36)
    config: dict


class JobInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['backfill', 'incremental', 'routine', 'verify', 'verify_calls', 'verify_tokens', 'native_logs', 'discover_outgoing', 'discover_tokens'] = 'backfill'
    request_limit: int = Field(default=100, ge=10, le=10000, strict=True)
    token_source_ids: list[str] | None = Field(default=None, min_length=1, max_length=128)
    token_rescan: bool = Field(default=False, strict=True)
    # first block of a group's first log discovery (a wallet followed going forward only); a later job continues
    # from the group's checkpoint as usual
    token_from_block: int | None = Field(default=None, ge=0, le=2**53-1, strict=True)

    @model_validator(mode='after')
    def token_options(self):
        if self.mode != 'discover_tokens' and (self.token_source_ids is not None or self.token_rescan
                                               or self.token_from_block is not None):
            raise ValueError('Token wallet selection, rescan and start block require token-history discovery')
        if self.token_source_ids is not None and (len(set(self.token_source_ids)) != len(self.token_source_ids)
                or any(len(value) != 36 for value in self.token_source_ids)):
            raise ValueError('Choose distinct existing token wallet source IDs')
        return self


class ControlInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    action: Literal['pause', 'resume', 'cancel']
    request_limit: int | None = Field(default=None, ge=10, le=10000, strict=True)


LANES = {'solana': {'solana'}, 'utxo': {'utxo', 'blockchair'},
         'cryptoapis': {'cryptoapis'}, 'cosmos': {'cosmos'}, 'cardano': {'cardano'}, 'algorand': {'algorand'},
         'thorchain': {'thorchain'}, 'hyperliquid': {'hyperliquid'}, 'tezos': {'tezos'}}


def lane_of(provider, config=None):
    """EVM wallets get one lane per chain (the shared Infura credit and Blockscout schedules still pace them
    together); other providers one lane each."""
    if provider in ('infura', 'evm_public'):
        return 'evm:' + ((config or {}).get('network') or '')
    return next((lane for lane, providers in LANES.items() if provider in providers), provider)


class IngestionService:
    def __init__(self, repository, credentials=None, http_transport=None):
        self.repository = repository
        self.credentials = credentials or Credentials.from_config()
        self.http_transport = http_transport
        self.synthetic = http_transport is not None
        self.stop_event = threading.Event()
        # Idle lanes sleep until a job is queued or resumed: a counter under a condition, so each lane sees every
        # wake once (a shared Event, once set, would never let a lane sleep again).
        self.wakeup, self.wakes = threading.Condition(), 0
        self.thread, self.lock_file = None, None
        self.keeper = None                           # one open connection while the lanes run (_hold_open)
        self.poll = None                             # seconds between looks for jobs another process queued (None: wakes only)
        self.on_finished = lambda: None              # called when a job is over: what it brought can be classified
        self.worker_status = 'stopped'
        self.last_calls = {}
        self.next_credit_send = {}
        self.credit_rates = {}
        self.execution_lock = threading.Lock()
        self.lane_locks, self.locks_guard, self.pace_lock = {}, threading.Lock(), threading.Lock()
        self.threads = []

    def catalog(self):
        return {'sources': self.repository.sources(), 'credentials': self.repository.credentials(), 'networks': NETWORKS,
                'limitations': LIMITATIONS, 'worker_status': self.worker_status, 'synthetic': self.synthetic}

    def create_credential(self, value):
        return self.repository.add_credential(value.label, value.provider)

    def source_detail(self, source_id):
        return {'source': self.repository.source(source_id), 'jobs': self.repository.jobs(source_id),
                'coverage': self.repository.coverage(source_id), 'records': self.repository.records(source_id),
                'synthetic': self.synthetic}

    def records(self, source_id, page, family):
        self.repository.source(source_id)
        return self.repository.records(source_id, page, family)

    def record(self, record_id):
        return self.repository.record(record_id)

    def payload(self, sha):
        return self.repository.payload(sha)

    def create_source(self, value):
        try:
            model = {'infura': InfuraConfig, 'evm_public': InfuraConfig, **CONFIGS}[value.provider]
            config = model.model_validate(value.config).model_dump(mode='json')
        except ValidationError:
            raise ValueError('Source configuration is invalid. Check its date, network, address and start block.') from None
        if 'since' in config and date.fromisoformat(config['since']) > datetime.now(timezone.utc).date():
            raise ValueError('History start date must not be in the future')
        if value.provider in ('infura', 'evm_public') and bool(NETWORKS[config['network']].get('public_rpc')) != (value.provider == 'evm_public'):
            raise ValueError('Choose the matching Infura or public EVM provider for this network')
        if value.provider in ('infura', 'evm_public') and config['native_history'] == 'traces' and config['network'] != 'ethereum':
            raise ValueError('This trace adapter currently supports Ethereum only; choose block scanning or leave native history pending')
        if value.provider in ('infura','evm_public') and config['native_history']=='protocol_logs' and config['network']!='polygon':
            raise ValueError('Native protocol log history currently supports Polygon mainnet')
        if config.get('scope') == 'transactions':
            raise ValueError('Transaction reference sets for exchange funding are no longer created; register a wallet address')
        return self.repository.add_source(value.label, value.provider, value.owner_id, config, value.credential_id)

    def create_job(self, source_id, value):
        source = self.repository.source(source_id)
        if source['provider'] not in SourceInput.model_fields['provider'].annotation.__args__:
            raise ValueError('This source is no longer synced (exchange and file sources were retired)')
        if source['config'].get('scope') == 'transactions' and value.mode not in ('verify', 'verify_calls'):
            raise ValueError('Transaction reference sources support verification of their known set, not wallet scans')
        streams, checkpoints = streams_for(source), self.repository.checkpoints(source_id)
        proof_scope = {}
        if value.mode == 'routine':
            # A scheduled catch-up of a wallet whose change check moved: the history passes only. Proof
            # passes (receipts and call traces of indexed transactions) and balance snapshots stay
            # available as explicit verification jobs.
            # A nonce search only names a transaction: its details are read in the same job, or the wallet's
            # feed could never book it.
            named = 'nonce_transactions' in streams
            light = [name for name in streams if name not in ('rpc_calls', 'state') and (name != 'rpc_transactions' or named)]
            if any(name.startswith('indexed_') for name in streams) or len(light) < len(streams):
                streams = light or streams
                if named:
                    proof_scope = {'references_only': True}
        token_plan = {}
        if value.mode == 'discover_tokens':
            from .evm_token_history import wallet_plan
            token_plan = wallet_plan(self.repository, source, value.token_source_ids)
            streams = ['token_history', 'rpc_transactions']
        if value.mode == 'verify_tokens':
            if source['provider'] not in ('infura', 'evm_public') or source['config'].get('scope') == 'transactions':
                raise ValueError('Token-state verification requires an EVM wallet source')
            streams = ['token_state']
        if value.mode == 'native_logs':
            if source['provider'] not in ('infura', 'evm_public') or source['config'].get('network') != 'polygon':
                raise ValueError('Native protocol log discovery currently requires a Polygon wallet source')
            streams = ['polygon_native_logs', 'rpc_transactions']
        if value.mode == 'discover_outgoing':
            if source['provider'] not in ('infura', 'evm_public') or source['config'].get('scope') == 'transactions':
                raise ValueError('Outgoing nonce discovery requires an EVM wallet source')
            streams = ['nonce_transactions', 'rpc_transactions', 'state']
        if value.mode in ('verify', 'verify_calls'):
            bitcoin_references = (source['provider'] == 'utxo' and source['config'].get('scope') == 'transactions'
                                  and source['config']['network'] == 'bitcoin')
            other_references = source['provider'] in ('cardano','solana') and source['config'].get('scope') == 'transactions'
            if (bitcoin_references or other_references) and value.mode == 'verify_calls':
                raise ValueError('Contract execution verification requires an EVM source')
            if not bitcoin_references and not other_references and source['provider'] not in ('infura', 'evm_public'):
                raise ValueError('Discovered-transaction RPC verification requires an EVM source')
            if value.mode == 'verify_calls' and source['config']['network'] not in (
                    'ethereum', 'base', 'arbitrum', 'optimism', 'polygon', 'binance-smart-chain', 'opbnb', 'monad'):
                raise ValueError('Execution-call verification is not enabled for this network protocol')
            # Verify the known transaction set without rescanning every log
            # range. This does not establish completeness of that known set.
            streams = (['known_transactions'] if other_references else ['bitcoin_transactions'] if bitcoin_references else
                       ['rpc_calls' if value.mode == 'verify_calls' else 'rpc_transactions'])
        anchors = []
        ranges = {}
        cutoff = (None if source['provider'] in ('infura','evm_public','algorand','cosmos','thorchain') else int(time.time()))
        for stream in streams:
            if source['provider'] in ('infura', 'evm_public'):
                start, end, overlap = source['config']['from_block'], None, 64
            elif source['provider'] == 'algorand':
                start, end, overlap = 0, None, 10
            elif source['provider'] == 'cosmos':
                start, end, overlap = 1, None, 10
            elif source['provider'] == 'thorchain':
                start, end, overlap = source['config']['from_height'], None, 10
            else:
                start, end, overlap = 0, cutoff, 0
            if value.mode in ('incremental', 'routine') and stream in checkpoints:
                checkpoint = checkpoints[stream]
                # Cursor-based providers reread identities safely; an epoch
                # checkpoint is not an RPC slot or a provider cursor.
                if source['provider'] in ('infura', 'evm_public', 'algorand', 'cosmos'):
                    start = max(start, int(checkpoint['range_end']) - overlap)
                anchor = json.loads(checkpoint['anchor_json'])
                if anchor and anchor not in anchors:
                    anchors.append(anchor)
            ranges[stream] = [start, end]
        if value.mode in ('incremental', 'routine') and 'rpc_calls' in ranges:
            indexed_starts = [ranges[name][0] for name in streams if name.startswith('indexed_')]
            if indexed_starts:
                # The first automatic execution stage has no own checkpoint.
                # Follow the indexed update window rather than tracing every
                # old contract interaction merely because this stream is new.
                if 'rpc_calls' in checkpoints:indexed_starts.append(ranges['rpc_calls'][0])
                ranges['rpc_calls'][0] = min(indexed_starts)
        if token_plan and not value.token_rescan and 'token_history' in checkpoints:
            checkpoint = checkpoints['token_history']
            anchor = json.loads(checkpoint['anchor_json'])
            if (anchor.get('token_scope_sha256') == token_plan['token_scope_sha256']
                    and anchor.get('token_event_profile') == token_plan['token_event_profile']):
                ranges['token_history'][0] = max(source['config']['from_block'], int(checkpoint['range_end']) - 64)
                anchors.append(anchor)
        if token_plan and value.token_from_block is not None:
            for stream in ('token_history', 'rpc_transactions'):
                ranges[stream][0] = max(ranges[stream][0], value.token_from_block)
        if source['provider'] in ('infura', 'evm_public') and 'receipts' in ranges:
            ranges['receipts'][0] = min(ranges[name][0] for name in streams if name not in ('state', 'receipts'))
        elif 'balances' in ranges:
            ranges['balances'][0] = ranges['balances'][1]
        index_access = {}
        if source['provider'] in ('infura', 'evm_public') and any(name.startswith('indexed_') for name in streams):
            indexes = [c for c in self.repository.credentials() if c['provider'] == 'blockscout_pro' and c['configured']]
            if len(indexes) > 1:
                raise ValueError('Only one configured Blockscout Pro index credential may be active; no key was selected automatically.')
            if indexes:
                # Bind the auxiliary reference when queueing, not while reading
                # an older paused job. Never reinterpret its existing cursor.
                index_access['blockscout_pro_credential_id'] = indexes[0]['id']
        job = self.repository.create_job(source_id, value.mode, {'prepared': False, 'ranges': ranges, 'previous_anchors': anchors, **token_plan, **index_access, **proof_scope}, streams, value.request_limit)
        self.wake()
        return job

    def control(self, job_id, value):
        job = self.repository.job(job_id)
        source = self.repository.source(job['source_id'])
        # an EVM job rechecks its pinned block before and after every page, so with that block intact nothing was
        # skipped, and with it changed the job is held again; a job stopped before it pinned one starts over
        rechecked = source['provider'] in ('infura', 'evm_public') and job['plan'].get('prepared')
        if value.action == 'resume' and job['error_code'] == 'reorg' and not rechecked:
            raise IngestionError('reorg', 'Cancel the held job and start a new backfill so the changed range is not skipped.')
        result = self.repository.control(job_id, value.action, value.request_limit)
        self.wake()
        self.on_finished()                           # paused or cancelled: what it brought so far can be classified
        return result

    def resume_waiting(self, credential_id):
        """Resume the jobs that stopped because this credential had no key yet."""
        for source in self.repository.sources():
            if source['credential_id'] != credential_id:
                continue
            for job in self.repository.jobs(source['id']):
                if job['source_id'] == source['id'] and job['status'] in ('paused', 'blocked') and job['error_code'] == 'credentials_missing':
                    self.repository.control(job['id'], 'resume')
        self.wake()

    def _throttle(self, source, request):
        if self.stop_event.is_set():
            raise IngestionError('app_stopping', 'The app is stopping. Resume this job after restart.')
        if self.synthetic:
            return
        if request.get('provider') == 'infura':
            # Reserve the cost after this actual send. In particular a cheap
            # header waits for the preceding expensive log read's reservation.
            # All networks using the same credential share the same schedule;
            # every HTTP or RPC retry traverses this boundary again.
            key = source['credential_id']
            rate = self.credit_rates.get(key, INFURA_CREDITS_PER_SECOND)
            credits = infura_credits(request)
            with self.pace_lock:                       # lanes reserve their slots one at a time
                previous = self.next_credit_send.get(key, 0)
                start = max(time.monotonic(), previous)
                self.next_credit_send[key] = start + credits / rate
            delay = max(0, start - time.monotonic())
            if self.stop_event.wait(delay):
                with self.pace_lock:                   # a send that never happens gives its slot back
                    if self.next_credit_send.get(key) == start + credits / rate:
                        self.next_credit_send[key] = previous
                raise IngestionError('app_stopping', 'The app is stopping. Resume this job after restart.')
            return {'estimated_credits': credits, 'credits_per_second': rate, 'wait_seconds': round(delay, 6)}
        key = 'public:' + source['provider'] if source['provider'] in PUBLIC_PROVIDERS else source['credential_id']
        if request.get('provider') == 'evm_public':
            # Public overrides (finality/traces) do not consume Infura credits.
            key = 'public:evm:' + request['network']
        interval = {'blockchair': 2.1, 'cryptoapis': 1}.get(
            source['provider'], 0.5 if source['provider'] in PUBLIC_PROVIDERS else 0.2)
        if request.get('provider') == 'blockchair' and source['provider'] != 'blockchair':
            # Keyless Blockchair blacklists an IP for a while after a burst: one slow schedule for every source
            key, interval = 'public:blockchair', 3.0
        if request.get('provider') == 'blockscout_pro':
            # One auxiliary key can serve multiple primary RPC sources.
            key, interval = 'index:blockscout_pro', 1.1
        with self.pace_lock:
            start = max(time.monotonic(), self.last_calls.get(key, 0) + interval)
            self.last_calls[key] = start
        delay = max(0, start - time.monotonic())
        if self.stop_event.wait(delay):
            raise IngestionError('app_stopping', 'The app is stopping. Resume this job after restart.')

    def _rate_feedback(self, source, request, outcome):
        if self.synthetic or request.get('provider') != 'infura':
            return
        key = source['credential_id']
        rate = self.credit_rates.get(key, INFURA_CREDITS_PER_SECOND)
        if outcome == 'rate_limited':
            # A local estimate cannot establish the actual shared account limit.
            # Slow all jobs on this key and cool down before the next attempt.
            rate = max(25, rate / 2)
            self.credit_rates[key] = rate
            self.next_credit_send[key] = max(self.next_credit_send.get(key, 0),
                time.monotonic() + max(5, infura_credits(request) / rate))
        elif outcome == 'success':
            # Isolated gateway rejections must not trap the shared key at the
            # minimum rate. Recover gradually on accepted sends, within the
            # original conservative ceiling; existing send debt is preserved.
            self.credit_rates[key] = min(INFURA_CREDITS_PER_SECOND, rate + 5)

    def step(self, job_id):
        source = self.repository.source(self.repository.job(job_id)['source_id'])
        lane = lane_of(source['provider'], source['config'])
        with self.locks_guard:
            lock = self.lane_locks.setdefault(lane, threading.Lock())
        with lock:
            job = self.repository.job(job_id)
            if job['status'] not in ('queued', 'running'):
                return
            source = self.repository.source(job['source_id'])
            stream = next((s for s in job['streams'] if s['status'] != 'completed'), None)
            if (job['plan'].get('prepared') and source['provider'] in ('infura', 'evm_public')
                    and stream and stream['name'] in ('polygon_native_logs', 'nonce_transactions', 'token_history')):
                proof_stream = next((s for s in job['streams'] if s['name'] == 'rpc_transactions'
                                     and s['status'] != 'completed'), None)
                if proof_stream:
                    start, end = job['plan']['ranges']['rpc_transactions']
                    if self.repository.verification_candidates(source['id'], start, end, '', bool(job['plan'].get('references_only'))):
                        # Verify discovered facts while the long scan continues.
                        # Never finish this stream early on an empty candidate set.
                        stream = proof_stream
            # A last page may have committed just after a pause. Resuming then needs
            # only to finalize the job, not to fetch or post that page again.
            if stream is None:
                with self.repository.connection(True) as db:
                    db.execute("UPDATE jobs SET status='completed' WHERE id=? AND status IN ('queued','running')", (job_id,))
                return
            transport = ProviderTransport({}, max(0, job['request_limit']-job['requests_used']),
                                          lambda: self.repository.nonce(source['credential_id']),
                                          self.http_transport, lambda request: self._throttle(source, request),
                                          log_batch_size=1 if source['provider'] == 'infura' else 16,
                                          feedback=lambda request, outcome: self._rate_feedback(source, request, outcome))
            name = stream['name'] if job['plan']['prepared'] else 'prepare'
            try:
                if not source['credentials_ready']:
                    raise IngestionError('credentials_missing', 'This service has no API key yet. Enter it on the Sources page (or run finsoft keys set); the sync then resumes.')
                if not transport.budget:
                    raise IngestionError('request_budget', 'This batch reached its request budget. Resume to continue from the saved page.')
                if source['provider'] not in PUBLIC_PROVIDERS:
                    provider = CREDENTIAL_PROVIDERS.get(source['provider'], source['provider'])
                    transport.secrets = dict(validate_secret(provider, self.credentials.get(source['credential_id'])))
                if index_reference := job['plan'].get('blockscout_pro_credential_id'):
                    index_credential = self.repository.credential(index_reference)
                    if index_credential['provider'] != 'blockscout_pro' or not index_credential['configured']:
                        raise IngestionError('credentials_invalid', 'The saved Blockscout Pro index credential is unavailable. No history cursor was advanced.')
                    index_secret = validate_secret('blockscout_pro', self.credentials.get(index_reference))
                    transport.secrets['blockscout_api_key'] = index_secret['api_key']
                if source['provider'] in ('infura', 'evm_public'):
                    adapter = InfuraAdapter(self.repository)
                else:
                    from .connectors import adapter_for
                    adapter = adapter_for(source['provider'], self.repository, source=source)
                if not job['plan']['prepared']:
                    prepared = adapter.prepare(source, job['plan'], transport)
                    plan, records = (prepared.plan, prepared.records) if isinstance(prepared, Preparation) else (prepared, [])
                    self.repository.save_preparation(job_id, plan, transport.fetches, records)
                    return
                candidates = None
                if name == 'known_transactions':
                    family = 'cardano_tx_reference' if source['provider']=='cardano' else 'solana_transaction_reference'
                    candidates = self.repository.reference_verification_candidates(source['id'], family,
                        source['provider']+'_transaction_block', stream['cursor'].get('after',''))
                if name == 'bitcoin_transactions':
                    candidates = self.repository.bitcoin_verification_candidates(source['id'], stream['cursor'].get('after', ''))
                if name in ('receipts', 'rpc_transactions', 'rpc_calls'):
                    start, end = job['plan']['ranges'][name]
                    select = (self.repository.execution_candidates if name == 'rpc_calls' else
                              self.repository.verification_candidates if name == 'rpc_transactions' else self.repository.receipts)
                    # Discovery can append a lower-sorting hash after an earlier
                    # proof page. Persisted proof identities, not hash order, are
                    # the completion control for this evolving candidate set.
                    after = '' if name in ('rpc_transactions','rpc_calls') else stream['cursor'].get('after', '')
                    scope = (bool(job['plan'].get('references_only')),) if name == 'rpc_transactions' else ()
                    candidates = select(source['id'], start, end, after, *scope)
                    if name == 'rpc_transactions' and candidates:
                        # Reserve four reads per hash plus both anchor checks,
                        # allowing an extra attempt around the full-block path.
                        # Provider retries can still hold a page at its budget;
                        # no incomplete proof advances the cursor.
                        capacity = max(0, (transport.budget - 2) // 4)
                        if not capacity:
                            raise IngestionError('request_budget', 'This batch reached its request budget. Resume to continue from the saved page.')
                        candidates = candidates[:capacity]
                page = adapter.page(source, job, stream, transport, candidates)
                if source['provider'] in ('infura', 'evm_public'):
                    # State/log queries use block numbers; verify the hash again
                    # after the responses, before making their cursor durable.
                    adapter.check_anchor(source, job['plan'], transport)
                self.repository.save_page(job_id, name, page, transport.fetches)
            except IngestionError as error:
                self.repository.fail(job_id, name, error, transport.fetches)
            except Exception:
                # Do not serialize arbitrary transport/credential exceptions; they
                # can contain signed URLs, authentication headers or response data.
                self.repository.fail(job_id, name, IngestionError('internal_error', 'This page could not be committed. Its cursor was not advanced. Review the local setup before resuming.'), transport.fetches)

    def start(self, wait=False):
        """Take the store's worker lock and start the lanes. ``wait``: when another process holds the lock
        (e.g. the previous server still shutting down), keep trying every few seconds instead of giving up."""
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        if not self._lock():
            self.worker_status = 'another_process'
            if wait:
                def retry():
                    while not self.stop_event.wait(3):
                        if self._lock():
                            self._begin()
                            return
                self.thread = threading.Thread(target=retry, name='finsoft-sync-wait', daemon=True)
                self.thread.start()
            return
        self._begin()

    def _lock(self):
        lock = Path(str(self.repository.path) + '.worker.lock')
        handle = lock.open('a+b')
        os.chmod(lock, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return False
        self.lock_file = handle
        return True

    def _begin(self):
        self.repository.recover()
        # Jobs the restart interrupted carry on from their saved page (the schedule depends on them).
        with self.repository.connection(True) as db:
            # Only ordinary history syncs; deep scans and verifications wait for the owner.
            db.execute("UPDATE jobs SET status='queued', message=NULL, updated_at=? WHERE status='paused' AND message LIKE 'The app restarted%' "
                       "AND mode IN ('routine', 'incremental', 'backfill')",
                       (now(),))
        self.keeper = self._hold_open()
        self.worker_status = 'running'
        # One lane per provider family: their rate limits are separate, so they sync in parallel; within a
        # lane jobs run one at a time, oldest first, so each wallet finishes before the next starts.
        lanes = sorted({lane_of(x['provider'], x['config']) for x in self.repository.sources()})
        self.lanes = set(lanes)
        # one thread per lane, and one for jobs of lanes added later (a wallet the owner just added)
        self.threads = [threading.Thread(target=self._run, args=(lane,), name=f'finsoft-sync-{lane}', daemon=True)
                        for lane in lanes + [None]]
        self.thread = self.threads[0]
        for thread in self.threads:
            thread.start()

    def _hold_open(self):
        """Keep the store's write-ahead-log files in place while the lanes run: SQLite deletes them when the last
        connection closes and makes them again at the next open, which floods the system's file events. The
        connection must read once (SQLite opens lazily) and never hold a transaction (that would stop checkpoints)."""
        db = None
        try:
            db = sqlite3.connect(self.repository.path.as_uri() + '?mode=rw', uri=True, timeout=30, check_same_thread=False)
            db.execute('SELECT 1 FROM jobs LIMIT 1').fetchall()
            return db
        except sqlite3.Error as error:               # the lanes work without it
            print(f"FinSoft sync store: not held open ({type(error).__name__})", flush=True)
            if db:
                db.close()
            return None

    def wake(self):
        """Wake the idle lanes: a job was queued or resumed."""
        with self.wakeup:
            self.wakes += 1
            self.wakeup.notify_all()

    def _idle(self, seen, timeout=None):
        """Sleep until woken after ``seen`` wakes, the timeout (if any), or stop."""
        with self.wakeup:
            self.wakeup.wait_for(lambda: self.wakes != seen or self.stop_event.is_set(), timeout)

    def _run(self, lane=None):
        last = None                                  # the job this lane stepped before this look
        try:
            while not self.stop_event.is_set():
                try:
                    woken = self.wakes                   # read before looking, so a wake during the look is not missed
                    job = next((j for j, provider, config in self.repository.open_jobs()
                                if (lane_of(provider, config) == lane if lane else lane_of(provider, config) not in self.lanes)), None)
                    if last and job != last:         # it is no longer open: completed, held or cancelled
                        last = None
                        self.on_finished()
                    if job:
                        last = job
                        self.step(job)
                    else:
                        self._idle(woken, self.poll)
                except Exception as error:
                    # A lane never dies on one failure (e.g. a locked database): log its kind and carry on.
                    # No traceback or message: HTTP errors can carry a URL with an API key.
                    print(f"FinSoft sync lane {lane}: {type(error).__name__}", flush=True)
                    self.stop_event.wait(5)
        finally:
            if all(not t.is_alive() or t is threading.current_thread() for t in self.threads):
                if self.keeper:
                    self.keeper.close(); self.keeper = None
                if self.lock_file:
                    self.lock_file.close(); self.lock_file = None
                self.worker_status = 'stopped'

    def stop(self):
        self.stop_event.set(); self.wake()
        for thread in self.threads or ([self.thread] if self.thread else []):
            thread.join(timeout=20)
