"""Mutable local job state and immutable evidence; no legacy-table dependencies."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import uuid4, uuid5, NAMESPACE_URL

from .domain import CREDENTIAL_PROVIDERS, PUBLIC_PROVIDERS, IngestionError, encode, now

APPLICATION_ID = 1179209289
HISTORY_MODES = ('backfill', 'incremental', 'routine')     # a wallet's own syncs; other modes are searches and proofs
SOURCE_SQL = '''SELECT s.*,o.label owner_label,o.tax_scope,c.configured credentials_ready,
    (SELECT j.status FROM jobs j WHERE j.source_id=s.id OR EXISTS
        (SELECT 1 FROM json_each(j.plan_json,'$.token_wallets') wallet WHERE json_extract(wallet.value,'$.source_id')=s.id)
        ORDER BY j.created_at DESC,j.id DESC LIMIT 1) latest_job_status,
    (SELECT COUNT(*) FROM records r WHERE r.source_id=s.id) record_count
    FROM sources s LEFT JOIN owners o ON o.id=s.owner_id JOIN credentials c ON c.id=s.credential_id'''


def initialize(path):
    """Create exclusively, publish atomically, never replace an existing database."""
    path = Path(path).resolve()
    if path.exists():
        raise FileExistsError('Ingestion database already exists')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, staging = tempfile.mkstemp(prefix='.ingestion-', suffix='.sqlite', dir=path.parent)
    os.close(handle)
    try:
        with closing(sqlite3.connect(staging)) as db:
            db.executescript(Path(__file__).with_name('schema.sql').read_text())
            db.execute('INSERT INTO schema_migrations VALUES(1,?)', (now(),))
            db.commit()
            db.executescript(Path(__file__).with_name('migration_002.sql').read_text())
            db.execute('INSERT INTO schema_migrations VALUES(2,?)', (now(),))
            db.commit()
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        os.link(staging, path)
    finally:
        os.unlink(staging)


class IngestionRepository:
    def __init__(self, path):
        self.path = Path(path).resolve()
        if not self.path.exists():
            try:
                initialize(self.path)
            except FileExistsError:
                pass  # Another initializer published first; validate its schema.
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=ro', uri=True)) as db:
            db.execute('PRAGMA query_only=ON')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if (db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID
                    or version not in (1, 2)):
                raise ValueError('Expected a FinSoft ingestion database; source databases cannot be used here')
            if db.execute('SELECT version FROM schema_migrations ORDER BY version').fetchall() != ([(1,)] if version == 1 else [(1,), (2,)]):
                raise ValueError('Unknown ingestion schema')
        if version == 1:
            self._upgrade()
        # Write-ahead logging: readers (the feed, change checks) never block the sync lanes' writes.
        try:
            with closing(sqlite3.connect(self.path, timeout=30)) as db:
                if db.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                    db.execute('PRAGMA journal_mode=WAL')
        except sqlite3.OperationalError:
            pass  # another process holds it now; the next open switches it

    def _upgrade(self):
        """Back up a known application schema, then migrate in one transaction."""
        import fcntl
        from .__main__ import backup
        with Path(str(self.path) + '.migration.lock').open('a+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with closing(sqlite3.connect(self.path)) as db:
                if db.execute('PRAGMA user_version').fetchone()[0] == 2:
                    return
                if db.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID:
                    raise ValueError('Only the application ingestion database can be migrated')
                backup(self.path, Path(str(self.path) + '.pre-v2-' + uuid4().hex + '.sqlite'))
                try:
                    db.executescript('BEGIN IMMEDIATE;\n' + Path(__file__).with_name('migration_002.sql').read_text())
                    db.execute('INSERT INTO schema_migrations VALUES(2,?)', (now(),))
                    if db.execute('PRAGMA foreign_key_check').fetchall():
                        raise ValueError('Migration foreign-key validation failed')
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA synchronous=FULL')
        try:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def unpack_source(row):
        result = dict(row)
        result['config'] = json.loads(result.pop('config_json'))
        return result



    def credentials(self):
        with self.connection() as db:
            return [dict(r) for r in db.execute('SELECT id,provider,label,configured FROM credentials ORDER BY rowid')]

    def credential(self, credential_id):
        with self.connection() as db:
            row = db.execute('SELECT id,provider,label,configured FROM credentials WHERE id=?', (credential_id,)).fetchone()
            if row is None:
                raise KeyError(credential_id)
            return dict(row)

    def add_credential(self, label, provider):
        identifier = str(uuid4())
        with self.connection(True) as db:
            db.execute('INSERT INTO credentials(id,provider,label) VALUES(?,?,?)',
                       (identifier, provider, label))
        return self.credential(identifier)

    def configured(self, credential_id):
        with self.connection(True) as db:
            if db.execute('UPDATE credentials SET configured=1 WHERE id=?', (credential_id,)).rowcount != 1:
                raise KeyError(credential_id)

    def nonce(self, credential_id):
        with self.connection(True) as db:
            previous = db.execute('SELECT last_nonce FROM credentials WHERE id=?', (credential_id,)).fetchone()[0]
            value = max(time.time_ns() // 1_000_000, previous + 1)
            db.execute('UPDATE credentials SET last_nonce=? WHERE id=?', (value, credential_id))
            return str(value)

    def add_source(self, label, provider, owner_id, config, credential_id=None):
        identifier = str(uuid4())
        with self.connection(True) as db:
            if owner_id and not db.execute('SELECT 1 FROM owners WHERE id=?', (owner_id,)).fetchone():
                raise ValueError('Choose an existing owner or leave ownership unconfirmed')
            if credential_id:
                credential = db.execute('SELECT provider FROM credentials WHERE id=?', (credential_id,)).fetchone()
                if not credential or credential[0] != CREDENTIAL_PROVIDERS.get(provider, provider):
                    raise ValueError('Choose a credential reference for this provider')
            else:
                credential_id = str(uuid4())
                db.execute('INSERT INTO credentials(id,provider,label,configured) VALUES(?,?,?,?)',
                           (credential_id, CREDENTIAL_PROVIDERS.get(provider, provider),
                            label + (' · public/local access' if provider in PUBLIC_PROVIDERS else ' key'),
                            int(provider in PUBLIC_PROVIDERS)))
            db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?)',
                       (identifier, label, provider, owner_id, credential_id, encode(config), now()))
        return self.source(identifier)

    def update_source_config(self, source_id, config):
        with self.connection(True) as db:
            row = db.execute('SELECT config_json FROM sources WHERE id=?', (source_id,)).fetchone()
            if row is None:
                raise KeyError(source_id)
            if row[0] != encode(config):
                if db.execute("SELECT 1 FROM jobs WHERE source_id=? AND status IN ('queued','running','paused','blocked','held')", (source_id,)).fetchone():
                    raise ValueError('Finish or cancel open jobs before changing source configuration')
                db.execute('INSERT INTO source_revisions VALUES(?,?,?,?,?)', (str(uuid4()), source_id, row[0], encode(config), now()))
                db.execute('UPDATE sources SET config_json=? WHERE id=?', (encode(config), source_id))
        return self.source(source_id)




    def latest_values(self, source_id, family):
        """One latest observation per provider identity, stable by identity."""
        with self.connection() as db:
            rows = db.execute('''SELECT record_json FROM (
                SELECT record_json,external_id,ROW_NUMBER() OVER(PARTITION BY external_id ORDER BY observed_at DESC,rowid DESC) n
                FROM records WHERE source_id=? AND family=?) WHERE n=1 ORDER BY external_id''', (source_id, family))
            return [json.loads(r[0]) for r in rows]

    def pending_values(self, source_id, reference_family, value_family, limit=10):
        with self.connection() as db:
            rows = db.execute('''SELECT record_json FROM (
                SELECT r.record_json,r.external_id,ROW_NUMBER() OVER(PARTITION BY r.external_id ORDER BY r.observed_at DESC,r.rowid DESC) n
                FROM records r WHERE r.source_id=? AND r.family=? AND NOT EXISTS(
                    SELECT 1 FROM records v WHERE v.source_id=r.source_id AND v.family=? AND v.external_id=r.external_id))
                WHERE n=1 ORDER BY external_id LIMIT ?''', (source_id, reference_family, value_family, limit))
            return [json.loads(r[0]) for r in rows]

    def sources(self):
        with self.connection() as db:
            return [self.unpack_source(r) for r in db.execute(SOURCE_SQL + ' ORDER BY s.created_at,s.id')]

    def source(self, source_id):
        with self.connection() as db:
            source = db.execute(SOURCE_SQL + ' WHERE s.id=?', (source_id,)).fetchone()
            if source is None:
                raise KeyError(source_id)
            return self.unpack_source(source)

    def checkpoints(self, source_id):
        with self.connection() as db:
            return {r['stream']: dict(r) for r in db.execute('SELECT * FROM checkpoints WHERE source_id=?', (source_id,))}

    def create_job(self, source_id, mode, plan, streams, request_limit):
        """One open job per wallet. A search or proof that stopped (budget, provider, restart) must not keep a wallet
        from its routine sync: it is set aside (``held``, its cursor kept) and resumed when the wallet is free."""
        identifier, stamp = str(uuid4()), now()
        with self.connection(True) as db:
            holding = self.reserving_jobs(db, {source_id} | {row['source_id'] for row in plan.get('token_wallets', [])})
            if mode == 'routine' and all(job['status'] in ('paused', 'blocked') and job['mode'] not in HISTORY_MODES for job in holding):
                db.executemany("UPDATE jobs SET status='held' WHERE id=?", [(job['id'],) for job in holding])
            elif holding:
                raise IngestionError('job_exists', 'Resume or cancel the existing job before starting another range.')
            db.execute('INSERT INTO jobs(id,source_id,mode,status,plan_json,request_limit,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                       (identifier, source_id, mode, 'queued', encode(plan), request_limit, stamp, stamp))
            db.executemany('INSERT INTO job_streams(job_id,name) VALUES(?,?)', [(identifier, name) for name in streams])
        return self.job(identifier)

    @staticmethod
    def reserving_jobs(db, source_ids):
        """Open jobs that read any of these sources, as their own or as a member of a token group."""
        return [row for row in db.execute("SELECT id,source_id,mode,status,plan_json FROM jobs WHERE status IN ('queued','running','paused','blocked')")
                if source_ids & ({row['source_id']} | {member['source_id'] for member in json.loads(row['plan_json']).get('token_wallets', [])})]

    @staticmethod
    def unpack_job(row):
        result = dict(row)
        result['plan'] = json.loads(result.pop('plan_json'))
        return result

    def job(self, job_id):
        with self.connection() as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            job = self.unpack_job(row)
            job['streams'] = [{**dict(r), 'cursor': json.loads(r['cursor_json'])}
                              for r in db.execute('SELECT * FROM job_streams WHERE job_id=? ORDER BY rowid', (job_id,))]
            for stream in job['streams']:
                del stream['cursor_json']
            return job

    def jobs(self, source_id):
        with self.connection() as db:
            ids = [r[0] for r in db.execute('''SELECT id FROM jobs j WHERE source_id=? OR EXISTS
                (SELECT 1 FROM json_each(j.plan_json,'$.token_wallets') wallet WHERE json_extract(wallet.value,'$.source_id')=?)
                ORDER BY created_at DESC,id DESC LIMIT 30''', (source_id, source_id))]
        return [self.job(identifier) for identifier in ids]

    def token_jobs(self, source_id):
        """Log-discovery jobs of the groups a wallet belongs to (as the group's source or a member), newest first."""
        with self.connection() as db:
            ids = [r[0] for r in db.execute('''SELECT id FROM jobs j WHERE mode='discover_tokens' AND (source_id=? OR EXISTS
                (SELECT 1 FROM json_each(j.plan_json,'$.token_wallets') wallet WHERE json_extract(wallet.value,'$.source_id')=?))
                ORDER BY created_at DESC,id DESC LIMIT 30''', (source_id, source_id))]
        return [self.job(identifier) for identifier in ids]

    def recover(self):
        with self.connection(True) as db:
            db.execute("UPDATE jobs SET status='paused',message='The app restarted. Resume from the saved page.',updated_at=? WHERE status='running'", (now(),))

    def open_jobs(self):
        """(job id, provider, source config) of queued and running jobs, oldest first."""
        with self.connection() as db:
            return [(r[0], r[1], json.loads(r[2])) for r in db.execute(
                """SELECT j.id, s.provider, s.config_json FROM jobs j JOIN sources s ON s.id = j.source_id
                   WHERE j.status IN ('queued','running') ORDER BY j.created_at, j.id""")]

    def runnable(self, providers=None):
        """The next job to step: the oldest open job (of these providers), so a job finishes before the next starts."""
        with self.connection() as db:
            if providers is None:
                row = db.execute("SELECT id FROM jobs WHERE status IN ('queued','running') ORDER BY created_at,id LIMIT 1").fetchone()
            else:
                marks = ','.join('?' * len(providers))
                row = db.execute(f"""SELECT j.id FROM jobs j JOIN sources s ON s.id = j.source_id WHERE j.status IN ('queued','running')
                                     AND s.provider IN ({marks}) ORDER BY j.created_at, j.id LIMIT 1""", sorted(providers)).fetchone()
            return row[0] if row else None

    def control(self, job_id, action, request_limit=None):
        with self.connection(True) as db:
            job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if job is None:
                raise KeyError(job_id)
            permitted = {'resume': {'paused', 'blocked', 'held'}, 'pause': {'queued', 'running'},
                         'cancel': {'queued', 'running', 'paused', 'blocked', 'held'}}
            if job['status'] not in permitted[action]:
                raise IngestionError('invalid_job_state', 'This job cannot perform that action in its current state.')
            if action == 'resume' and job['status'] == 'held' and self.reserving_jobs(
                    db, {job['source_id']} | {m['source_id'] for m in json.loads(job['plan_json']).get('token_wallets', [])}):
                raise IngestionError('job_exists', 'Another sync of this wallet is open. Resume this job when it is over.')
            status = {'resume': 'queued', 'pause': 'paused', 'cancel': 'cancelled'}[action]
            limit = request_limit or job['request_limit']
            db.execute('UPDATE jobs SET status=?,request_limit=?,requests_used=CASE WHEN ? THEN 0 ELSE requests_used END,error_code=NULL,message=NULL,updated_at=? WHERE id=?',
                       (status, limit, action == 'resume', now(), job_id))
        return self.job(job_id)

    def narrow_blocked_token_query(self, job_id, expected_block, expected_span, max_blocks):
        """Refine a blocked request without resuming, skipping or changing its plan."""
        from .evm_token_retry import narrowed_cursor
        with self.connection(True) as db:
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            job = self.unpack_job(row)
            source_row = db.execute('SELECT * FROM sources WHERE id=?', (job['source_id'],)).fetchone()
            source = self.unpack_source(source_row)
            stream_row = db.execute("SELECT * FROM job_streams WHERE job_id=? AND name='token_history'", (job_id,)).fetchone()
            if stream_row is None:
                raise ValueError('The blocked job has no token-history page.')
            stream = dict(stream_row)
            stream['cursor'] = json.loads(stream.pop('cursor_json'))
            cursor = narrowed_cursor(source, job, stream, expected_block, expected_span, max_blocks)
            members = {source['id']} | {w['source_id'] for w in job['plan']['token_wallets']}
            for other in db.execute("SELECT id,source_id,plan_json FROM jobs WHERE id!=? AND status IN ('queued','running','paused','blocked')", (job_id,)):
                reserved = {other['source_id']} | {w['source_id'] for w in json.loads(other['plan_json']).get('token_wallets', [])}
                if members & reserved:
                    raise IngestionError('job_exists', 'Another unfinished job reserves a wallet in this token scan.')
            db.execute("UPDATE job_streams SET cursor_json=? WHERE job_id=? AND name='token_history'", (encode(cursor), job_id))
            return {'at': now(), 'action': 'narrow_blocked_token_query', 'job_id': job_id,
                    'source_id': source['id'], 'job_status': job['status'],
                    'before_cursor': stream['cursor'], 'after_cursor': cursor,
                    'plan_sha256': hashlib.sha256(row['plan_json'].encode()).hexdigest(),
                    'pinned_plan_changed': False, 'block_advanced': False, 'job_resumed': False,
                    'coverage_or_checkpoints_changed': False, 'evidence_or_financial_facts_changed': False}

    def _fetches(self, db, job_id, stream, fetches):
        ids = []
        for fetch in fetches:
            sha = hashlib.sha256(fetch.body).hexdigest()
            identifier = str(uuid4())
            db.execute('INSERT OR IGNORE INTO payloads VALUES(?,?,?,?)', (sha, fetch.body, len(fetch.body), fetch.content_type))
            db.execute('INSERT INTO fetches VALUES(?,?,?,?,?,?,?)',
                       (identifier, job_id, stream, fetch.requested_at, encode(fetch.request), fetch.status, sha))
            ids.append(identifier)
        return ids

    def _records(self, db, job, records, fetch_ids):
        added = 0
        for record in records:
            raw = encode(record.value)
            added += db.execute('INSERT OR IGNORE INTO records VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (str(uuid4()), job['source_id'], record.family, record.external_id,
                 hashlib.sha256(raw.encode()).hexdigest(), raw, now(), fetch_ids[record.fetch_index],
                 job['id'], record.tx_hash, record.block_number)).rowcount
        return added

    def save_preparation(self, job_id, plan, fetches, records=()):
        with self.connection(True) as db:
            job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            fetch_ids = self._fetches(db, job_id, 'prepare', fetches)
            self._records(db, job, records, fetch_ids)
            db.execute('UPDATE jobs SET plan_json=?,requests_used=requests_used+?,updated_at=? WHERE id=?', (encode(plan), len(fetches), now(), job_id))

    def save_page(self, job_id, stream, page, fetches):
        """Evidence, deduplication and cursor advancement share one transaction."""
        if page.checkpoint_anchor is not None and (not page.done or not isinstance(page.checkpoint_anchor, dict)):
            raise ValueError('A checkpoint anchor requires a completed page')
        with self.connection(True) as db:
            job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            fetch_ids = self._fetches(db, job_id, stream, fetches)
            added = self._records(db, job, page.records, fetch_ids)
            db.execute('UPDATE job_streams SET cursor_json=?,status=?,pages=pages+1,new_records=new_records+? WHERE job_id=? AND name=?',
                       (encode(page.cursor), 'completed' if page.done else 'running', added, job_id, stream))
            # A pause/cancel arriving during the HTTP request is preserved. The page is still durable.
            db.execute("UPDATE jobs SET status=CASE WHEN status='queued' THEN 'running' ELSE status END,requests_used=requests_used+?,updated_at=? WHERE id=?", (len(fetches), now(), job_id))
            if page.done:
                plan = json.loads(job['plan_json'])
                start, end = plan['ranges'][stream]
                anchor = page.checkpoint_anchor if page.checkpoint_anchor is not None else plan.get('anchor', {})
                db.execute('INSERT INTO coverage VALUES(?,?,?,?,?,?,?,?,?)',
                           (str(uuid4()), job['source_id'], job_id, stream, str(start), str(end), encode(anchor), page.coverage_status, now()))
                checkpointable = page.coverage_status == 'fetched_provider_range' or (
                    stream == 'polygon_native_logs' and page.coverage_status == 'polygon_native_event_range_only') or (
                    stream == 'nonce_transactions' and page.coverage_status == 'outgoing_nonce_range_only') or (
                    stream == 'token_history' and page.coverage_status == 'token_transfer_event_range_only') or (
                    stream == 'deso_history' and page.coverage_status == 'deso_address_index_range_only')
                if page.checkpoint and checkpointable and stream not in ('balances', 'state', 'receipts'):
                    db.execute('INSERT INTO checkpoints VALUES(?,?,?,?) ON CONFLICT(source_id,stream) DO UPDATE SET range_end=excluded.range_end,anchor_json=excluded.anchor_json',
                               (job['source_id'], stream, str(end), encode(anchor)))
            unfinished = db.execute("SELECT 1 FROM job_streams WHERE job_id=? AND status!='completed' LIMIT 1", (job_id,)).fetchone()
            if not unfinished and job['status'] not in ('paused', 'cancelled'):
                gaps = db.execute("SELECT 1 FROM coverage WHERE job_id=? AND status NOT IN ('fetched_provider_range','imported_file_only') LIMIT 1", (job_id,)).fetchone()
                db.execute("UPDATE jobs SET status=?,message=? WHERE id=? AND status NOT IN ('paused','cancelled')",
                           ('completed_with_gaps' if gaps else 'completed',
                            'Available evidence fetched; review explicit coverage gaps.' if gaps else 'Selected provider ranges fetched; history and costs still require reconciliation.', job_id))


    def fail(self, job_id, stream, error, fetches):
        with self.connection(True) as db:
            self._fetches(db, job_id, stream, fetches)
            db.execute("UPDATE jobs SET status=CASE WHEN status IN ('cancelled','paused') THEN status ELSE ? END,error_code=?,message=?,requests_used=requests_used+?,updated_at=? WHERE id=?",
                       ('paused' if error.code in ('request_budget', 'indexing_pending', 'app_stopping') else 'blocked', error.code,
                        error.message, len(fetches), now(), job_id))
            if error.code == 'reorg':
                source_id = db.execute('SELECT source_id FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
                db.execute("UPDATE coverage SET status='needs_reorg_review' WHERE source_id=?", (source_id,))
                db.execute('DELETE FROM checkpoints WHERE source_id=?', (source_id,))
























    def token_contract_candidates(self, source_id, end):
        """Freeze contracts from retained wallet-facing transfer candidates.

        Cross-source receipts can evidence the same controlled recipient. Neither
        an explorer's ticker/scale nor a four-topic NFT event becomes ERC-20 proof.
        The transaction below fixes the candidate set at preparation time.
        """
        from .providers import TRANSFER
        source = self.source(source_id)
        network, owner = source['config']['network'], source['config']['address'].lower()
        topic = '0x' + '0'*24 + owner[2:]
        candidates = {}
        def add(contract, record_id):
            if not isinstance(contract, str) or not re.fullmatch(r'0x[0-9a-fA-F]{40}', contract):
                return
            contract = contract.lower()
            entry = candidates.setdefault(contract, {'contract': contract, 'candidate_record_ids': [], 'candidate_record_count': 0})
            entry['candidate_record_count'] += 1
            if len(entry['candidate_record_ids']) < 8:
                entry['candidate_record_ids'].append(record_id)
            if len(candidates) > 10000:
                raise IngestionError('token_contract_bound', 'More than 10,000 candidate contracts need a separately reviewed scope.')
        with self.connection() as db:
            rows = db.execute('''WITH logs AS (
                SELECT r.id,j.value AS log FROM records r JOIN sources s ON s.id=r.source_id
                    JOIN json_each(r.record_json,'$.logs') j
                    WHERE r.family='evm_receipt' AND json_extract(s.config_json,'$.network')=?
                      AND r.block_number<=?
                UNION ALL
                SELECT r.id,r.record_json FROM records r JOIN sources s ON s.id=r.source_id
                    WHERE r.family='evm_log' AND json_extract(s.config_json,'$.network')=?
                      AND r.block_number<=?)
                SELECT id,json_extract(log,'$.address') contract FROM logs
                WHERE json_array_length(log,'$.topics')=3 AND lower(json_extract(log,'$.topics[0]'))=?
                  AND (lower(json_extract(log,'$.topics[1]'))=? OR lower(json_extract(log,'$.topics[2]'))=?)
                  AND coalesce(json_extract(log,'$.removed'),0)=0 ORDER BY id''',
                (network,end,network,end,TRANSFER,topic,topic))
            for row in rows: add(row['contract'], row['id'])
            for row in db.execute("SELECT id,record_json FROM records WHERE source_id=? "
                                  "AND family='evm_index_token' AND block_number<=? ORDER BY id", (source_id,end)):
                value = json.loads(row['record_json'])
                if value.get('tokenID') is not None or value.get('tokenId') is not None:
                    continue
                if owner in (str(value.get('from','')).lower(), str(value.get('to','')).lower()):
                    add(value.get('contractAddress'), row['id'])
        return [candidates[key] for key in sorted(candidates)]

    def receipts(self, source_id, start, end, after):
        with self.connection() as db:
            return [r[0] for r in db.execute('''SELECT DISTINCT tx_hash FROM records WHERE source_id=?
                AND tx_hash IS NOT NULL AND family IN ('evm_log','evm_trace','evm_transaction','evm_index_transaction','evm_index_internal','evm_index_token')
                AND block_number BETWEEN ? AND ? AND tx_hash>? ORDER BY tx_hash LIMIT 5''', (source_id, start, end, after))]

    def verification_candidates(self, source_id, start, end, after, references_only=False):
        """Discovered transactions whose details (transaction, receipt, block) are not stored yet.
        ``references_only``: just those a nonce search names, which no index or log describes."""
        found = '' if references_only else """'evm_log','evm_trace','evm_transaction','evm_index_transaction','evm_index_internal','evm_index_token',"""
        with self.connection() as db:
            return [r[0] for r in db.execute(f'''SELECT DISTINCT r.tx_hash FROM records r
                WHERE r.source_id=? AND r.tx_hash>? AND r.family IN
                 ({found}'evm_transaction_reference')
                AND (r.block_number BETWEEN ? AND ? OR r.family='evm_transaction_reference' AND r.block_number IS NULL)
                AND NOT EXISTS(SELECT 1 FROM records proof WHERE proof.source_id=r.source_id
                  AND proof.tx_hash=r.tx_hash AND proof.family='evm_transaction_block')
                ORDER BY r.tx_hash LIMIT 5''', (source_id, after, start, end))]

    def execution_candidates(self, source_id, start, end, after):
        with self.connection() as db:
            return [r[0] for r in db.execute('''SELECT DISTINCT r.tx_hash FROM records r
                WHERE r.source_id=? AND r.tx_hash>? AND r.block_number BETWEEN ? AND ?
                AND (r.family='evm_index_internal' OR r.family='evm_receipt' AND json_extract(r.record_json,'$.status') IS NULL
                  OR r.family='evm_transaction' AND json_extract(r.record_json,'$.input') NOT IN ('0x',''))
                AND EXISTS(SELECT 1 FROM records proof WHERE proof.source_id=r.source_id AND proof.tx_hash=r.tx_hash AND proof.family='evm_transaction_block')
                AND NOT EXISTS(SELECT 1 FROM records traced WHERE traced.source_id=r.source_id AND traced.tx_hash=r.tx_hash
                  AND (traced.family='evm_call_trace' OR traced.family='coverage_gap' AND json_extract(traced.record_json,'$.reason')='execution_trace_unavailable'))
                ORDER BY r.tx_hash LIMIT 5''', (source_id, after, start, end))]

    def transaction_proof(self, source_id, tx_hash):
        with self.connection() as db:
            result = {}
            for family in ('evm_transaction', 'evm_receipt'):
                row = db.execute('SELECT record_json FROM records WHERE source_id=? AND tx_hash=? AND family=? ORDER BY observed_at DESC,rowid DESC LIMIT 1',
                                 (source_id, tx_hash, family)).fetchone()
                if row is None:
                    raise ValueError('RPC transaction proof is required before tracing execution')
                result[family] = json.loads(row[0])
            return result

    def bitcoin_verification_candidates(self, source_id, after):
        return self.reference_verification_candidates(source_id, 'utxo_transaction_reference', 'bitcoin_transaction_proof', after)

    def reference_verification_candidates(self, source_id, reference_family, proof_family, after):
        with self.connection() as db:
            return [row[0] for row in db.execute('''SELECT DISTINCT r.tx_hash FROM records r
                WHERE r.source_id=? AND r.family=? AND r.tx_hash>?
                AND NOT EXISTS(SELECT 1 FROM records proof WHERE proof.source_id=r.source_id
                    AND proof.tx_hash=r.tx_hash AND proof.family=?)
                ORDER BY r.tx_hash LIMIT 1''', (source_id, reference_family, after, proof_family))]


    def job_has_identities(self, job_id, family, identities):
        if not identities:
            return False
        with self.connection() as db:
            return db.execute('SELECT 1 FROM records WHERE job_id=? AND family=? AND external_id IN ('
                              + ','.join('?' for _ in identities) + ') LIMIT 1',
                              (job_id, family, *identities)).fetchone() is not None

    def coverage(self, source_id):
        with self.connection() as db:
            return [dict(r) for r in db.execute('''SELECT c.* FROM coverage c JOIN jobs j ON j.id=c.job_id
                WHERE c.source_id=? OR EXISTS (SELECT 1 FROM json_each(j.plan_json,'$.token_wallets') wallet
                    WHERE json_extract(wallet.value,'$.source_id')=?) ORDER BY c.recorded_at DESC LIMIT 100''', (source_id, source_id))]

    def records(self, source_id, page=1, family=None):
        clauses, params = ['source_id=?'], [source_id]
        if family:
            clauses.append('family=?'); params.append(family)
        where = ' AND '.join(clauses)
        with self.connection() as db:
            total = db.execute(f'SELECT COUNT(*) FROM records WHERE {where}', params).fetchone()[0]
            rows = [dict(r) for r in db.execute(f'''SELECT id,family,external_id,fingerprint,observed_at,tx_hash,block_number
                FROM records WHERE {where} ORDER BY observed_at DESC,id DESC LIMIT 50 OFFSET ?''', (*params, (page-1)*50))]
        return {'items': rows, 'total': total, 'page': page, 'pages': max(1, (total+49)//50)}

    def record(self, record_id):
        with self.connection() as db:
            row = db.execute('''SELECT r.*,f.request_json,f.requested_at,f.payload_sha256,p.bytes
                FROM records r JOIN fetches f ON f.id=r.fetch_id JOIN payloads p ON p.sha256=f.payload_sha256
                WHERE r.id=?''', (record_id,)).fetchone()
            if row is None:
                raise KeyError(record_id)
            return dict(row)

    def payload(self, sha):
        with self.connection() as db:
            row = db.execute('SELECT * FROM payloads WHERE sha256=?', (sha,)).fetchone()
            if row is None:
                raise KeyError(sha)
            return dict(row)
