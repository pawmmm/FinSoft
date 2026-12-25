"""Sync store command line: initialization, credentials in the secret store, no-overwrite backups, history jobs."""
import argparse
import getpass
import json
import os
from pathlib import Path
import sys

from ..backup import sqlite_backup
from ..config import load
from .credentials import Credentials, validate_secret
from .credential_files import read_blockchair_key_file
from .domain import IngestionError
from .repository import IngestionRepository, initialize
from .secret_input import read_hidden
from .service import CredentialInput, IngestionService, JobInput


def backup(source, destination):
    sqlite_backup(source, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=load().ingestion_path)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init')
    setup = commands.add_parser('credentials', help='Save a credential reference\'s secret in the secret store (hidden input)')
    setup.add_argument('credential_id')
    setup.add_argument('--key-file', type=Path, metavar='PATH',
                       help='Import a local Blockchair key text/JSON file directly into the secret store')
    register = commands.add_parser('register-credential')
    register.add_argument('--provider', choices=['blockchair', 'cryptoapis', 'getblock', 'publicnode', 'blockscout_pro'], required=True)
    register.add_argument('--label', required=True)
    save = commands.add_parser('backup')
    save.add_argument('--destination', type=Path, required=True)
    history = commands.add_parser('start-history')
    history.add_argument('--request-limit', type=int, default=10000)
    history.add_argument('--report', type=Path, required=True)
    commands.add_parser('status')
    narrow = commands.add_parser('narrow-token-query', help='Reduce a blocked token query window without advancing or resuming it')
    narrow.add_argument('--job', required=True)
    narrow.add_argument('--expected-block', type=int, required=True)
    narrow.add_argument('--expected-span', type=int, required=True)
    narrow.add_argument('--max-blocks', type=int, required=True)
    narrow.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'init':
            initialize(args.database)
            print('Created a fresh private ingestion database.')
        elif args.command == 'backup':
            IngestionRepository(args.database)
            backup(args.database, args.destination)
            print('Saved and integrity-checked a new SQLite backup.')
        elif args.command == 'narrow-token-query':
            # Reserve a fresh private report before touching job state. No worker
            # or service is started; the existing paused/blocked controls remain.
            if not args.database.is_file():
                raise ValueError('Select the existing application ingestion database.')
            with os.fdopen(os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as report:
                try:
                    result = IngestionRepository(args.database).narrow_blocked_token_query(
                        args.job, args.expected_block, args.expected_span, args.max_blocks)
                except (IngestionError, ValueError, KeyError) as error:
                    json.dump({'action': 'narrow_blocked_token_query', 'status': 'rejected',
                               'job_id': args.job, 'state_changed': False,
                               'reason': error.message if isinstance(error, IngestionError) else
                                         'The job or its expected page did not pass validation.'}, report, indent=2)
                    report.write('\n'); report.flush(); os.fsync(report.fileno())
                    raise
                json.dump(result, report, indent=2, allow_nan=False)
                report.write('\n'); report.flush(); os.fsync(report.fileno())
            print('Saved a smaller request window. The same block, pinned range and blocked job are preserved; use the app to resume.')
        elif args.command in ('start-history', 'status'):
            repository = IngestionRepository(args.database)
            service = IngestionService(repository)
            if args.command == 'start-history':
                if args.report.exists():
                    raise FileExistsError('History report exists')
                value = JobInput(request_limit=args.request_limit)
                result = {'created_jobs': [], 'existing_sources': []}
                for source in repository.sources():
                    jobs = repository.jobs(source['id'])
                    if jobs:
                        result['existing_sources'].append({'source_id': source['id'], 'latest_job': jobs[0]['id'], 'status': jobs[0]['status']})
                    else:
                        job = service.create_job(source['id'], value)
                        result['created_jobs'].append({'source_id': source['id'], 'job_id': job['id']})
            else:
                with repository.connection() as db:
                    result = {'sources': db.execute('SELECT COUNT(*) FROM sources').fetchone()[0],
                              'jobs': [dict(r) for r in db.execute('SELECT status,COUNT(*) jobs FROM jobs GROUP BY status')],
                              'records': [dict(r) for r in db.execute('SELECT s.provider,COUNT(*) records FROM records r JOIN sources s ON s.id=r.source_id GROUP BY s.provider')],
                              'holds': [dict(r) for r in db.execute("SELECT s.label,j.error_code,j.message FROM jobs j JOIN sources s ON s.id=j.source_id WHERE j.status='blocked'")]}
            if args.command != 'status':
                with args.report.open('x') as output:
                    os.chmod(args.report, 0o600)
                    json.dump(result, output, indent=2)
                    output.write('\n')
                print('Saved a new private report. Registration and queueing do not certify complete history or post financial events.')
            else:
                print(json.dumps(result, indent=2))
        elif args.command == 'register-credential':
            credential = IngestionService(IngestionRepository(args.database)).create_credential(
                CredentialInput(provider=args.provider, label=args.label))
            print(f'Created local {credential["provider"]} credential reference: {credential["id"]}')
        else:
            if not sys.stdin.isatty() and args.key_file is None:
                raise ValueError('Run credential setup in a local interactive terminal; secrets are never accepted as arguments or piped input')
            repository = IngestionRepository(args.database)
            credential = repository.credential(args.credential_id)
            provider_name = {'infura': 'Infura', 'blockchair': 'Blockchair',
                             'cryptoapis': 'Crypto APIs', 'getblock': 'GetBlock', 'publicnode': 'PublicNode',
                             'blockscout_pro': 'Blockscout Pro'}.get(credential['provider'], credential['provider'])
            print(f'Configure read-only {provider_name} access: {credential["label"]}')
            if args.key_file is not None:
                if credential['provider'] != 'blockchair':
                    raise ValueError('Use --key-file only for a Blockchair reference')
                value = read_blockchair_key_file(args.key_file)
            elif credential['provider'] == 'getblock':
                value = {'api_key': read_hidden('GetBlock endpoint URL or access token: ')}
            elif credential['provider'] == 'publicnode':
                value = {'api_key': read_hidden('PublicNode token (not the URL): ')}
            elif credential['provider'] in {'blockchair', 'cryptoapis', 'blockscout_pro'}:
                value = {'api_key': read_hidden('API key: ')}
            else:
                value = {'api_key': getpass.getpass('Api Key: ')}
            if credential['provider'] == 'infura':
                optional = getpass.getpass('API key secret (optional; Enter if not required): ')
                if optional:
                    value['api_secret'] = optional
            Credentials.from_config().set(credential['id'], validate_secret(credential['provider'], value))
            repository.configured(credential['id'])
            print(f'Saved in the secret store. {provider_name} access has not yet been tested.' if credential['provider'] in {'blockchair', 'cryptoapis', 'getblock', 'publicnode', 'blockscout_pro'}
                  else 'Saved in the secret store. Return to the app and resume the source job.')
    except (KeyboardInterrupt, EOFError):
        print('\nCancelled.', file=sys.stderr)
        raise SystemExit(130) from None
    except FileExistsError:
        print('Destination already exists; it was not replaced.', file=sys.stderr)
        raise SystemExit(1) from None
    except OSError:
        print('The local database, source file or destination could not be accessed.', file=sys.stderr)
        raise SystemExit(1) from None
    except (IngestionError, ValueError, KeyError) as error:
        print(error.message if isinstance(error, IngestionError) else ('Unknown credential reference' if isinstance(error, KeyError) else str(error)), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
