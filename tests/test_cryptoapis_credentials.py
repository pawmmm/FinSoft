"""Single-key provider preparation has no network or wallet side effects."""
import sys

import pytest

from finsoft.ingestion import __main__ as cli
from finsoft.ingestion.credentials import validate_secret
from finsoft.ingestion.domain import IngestionError
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import CredentialInput, IngestionService, SourceInput


KEY = 'synthetic-cryptoapis-key-for-local-tests'


@pytest.mark.parametrize('provider', ['cryptoapis', 'getblock', 'publicnode'])
def test_hidden_setup_keeps_secret_out_of_database_and_output(tmp_path, monkeypatch, capsys, provider):
    path = tmp_path / 'ingestion.sqlite'
    monkeypatch.setattr(sys, 'argv', ['ingestion', '--database', str(path),
                                    'register-credential', '--provider', provider, '--label', 'FinSoft'])
    cli.main()
    repository = IngestionRepository(path)
    credential, = repository.credentials()
    assert credential['provider'] == provider and credential['configured'] == 0
    value = f'https://shared.eu-central-1.getblock.io/{KEY}/' if provider == 'getblock' else KEY
    saved = []
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'read_hidden', lambda *args, **kwargs: value)
    monkeypatch.setattr(cli.Credentials, 'set', lambda self, ref, value: saved.append((ref, value)))
    monkeypatch.setattr(sys, 'argv', ['ingestion', '--database', str(path), 'credentials', credential['id']])
    cli.main()
    assert saved == [(credential['id'], {'api_key': value})]
    assert repository.credential(credential['id'])['configured'] == 1
    assert repository.sources() == []
    with repository.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0
    output = capsys.readouterr()
    assert KEY not in output.out + output.err
    assert KEY.encode() not in path.read_bytes()
    assert 'access has not yet been tested' in output.out


@pytest.mark.parametrize('provider', ['cryptoapis', 'getblock', 'publicnode'])
def test_setup_rejects_piped_entry_before_reading_secret(tmp_path, monkeypatch, capsys, provider):
    repository = IngestionRepository(tmp_path / 'ingestion.sqlite')
    credential = IngestionService(repository).create_credential(CredentialInput(provider=provider, label='FinSoft'))
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    monkeypatch.setattr(cli, 'read_hidden', lambda *args: pytest.fail('Must not read a piped key'))
    monkeypatch.setattr(cli.Credentials, 'set', lambda *args: pytest.fail('Must not write a key'))
    monkeypatch.setattr(sys, 'argv', ['ingestion', '--database', str(repository.path), 'credentials', credential['id']])
    with pytest.raises(SystemExit):
        cli.main()
    assert repository.credential(credential['id'])['configured'] == 0
    capsys.readouterr()


@pytest.mark.parametrize('provider', ['cryptoapis', 'getblock', 'publicnode'])
def test_failed_keychain_write_does_not_mark_configured(tmp_path, monkeypatch, capsys, provider):
    repository = IngestionRepository(tmp_path / 'ingestion.sqlite')
    credential = IngestionService(repository).create_credential(CredentialInput(provider=provider, label='FinSoft'))
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(cli, 'read_hidden', lambda *args: KEY)
    def denied(*args):
        raise IngestionError('keychain_write', 'Keychain did not save this credential.')
    monkeypatch.setattr(cli.Credentials, 'set', denied)
    monkeypatch.setattr(sys, 'argv', ['ingestion', '--database', str(repository.path), 'credentials', credential['id']])
    with pytest.raises(SystemExit):
        cli.main()
    assert repository.credential(credential['id'])['configured'] == 0
    output = capsys.readouterr()
    assert KEY not in output.out + output.err


@pytest.mark.parametrize('value', [None, {}, {'api_key': ''}, {'api_key': KEY + '\n'},
                                   {'api_key': 'x' * 4097}, {'api_key': KEY, 'api_secret': KEY}])
@pytest.mark.parametrize('provider', ['cryptoapis', 'getblock', 'publicnode'])
def test_rejects_invalid_or_extra_secret_fields(value, provider):
    with pytest.raises(IngestionError) as result:
        validate_secret(provider, value)
    assert KEY not in result.value.message


def test_prepared_credential_does_not_enable_unimplemented_source():
    with pytest.raises(ValueError):
        SourceInput(provider='getblock', label='Not enabled', config={})


@pytest.mark.parametrize('token', ['https://base-rpc.publicnode.com/' + KEY, KEY + '/', 'a' * 15,
                                  'a' * 257, KEY + ' ', KEY + '\t'])
def test_publicnode_token_rejects_urls_and_non_path_characters_without_echo(token):
    with pytest.raises(IngestionError) as error:
        validate_secret('publicnode', {'api_key': token})
    assert KEY not in error.value.message
