import json

import pytest

from utils.config import load_accounts_config


@pytest.fixture
def base_accounts(monkeypatch):
	accounts = [
		{'name': 'first', 'email': 'first@example.com', 'password': 'first-password'},
		{'cookies': {'session': 'old-session'}, 'api_user': '123'},
	]
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps(accounts))
	monkeypatch.delenv('ANYROUTER_ACCOUNT_OVERRIDES', raising=False)
	return accounts


def test_only_selected_account_receives_new_credentials(monkeypatch, base_accounts):
	monkeypatch.setenv(
		'ANYROUTER_ACCOUNT_OVERRIDES',
		json.dumps(
			{
				'2': {'name': 'second', 'email': 'second@example.com', 'password': 'new-password'},
			}
		),
	)
	accounts = load_accounts_config()
	assert accounts is not None
	assert len(accounts) == 2
	assert accounts[0].email == 'first@example.com'
	assert accounts[0].password == 'first-password'
	assert accounts[1].has_login_credentials()
	assert accounts[1].email == 'second@example.com'
	assert accounts[1].password == 'new-password'
	assert accounts[1].api_user == '123'


@pytest.mark.parametrize(
	'override',
	[
		[],
		{'0': {'email': 'x', 'password': 'secret-value'}},
		{'4': {'email': 'x', 'password': 'secret-value'}},
		{'abc': {'email': 'x', 'password': 'secret-value'}},
		{'02': {'email': 'x', 'password': 'secret-value'}},
		{'2': {'email': 'x'}},
		{'2': {'email': 'x', 'password': ''}},
		{'2': {'email': 123, 'password': 'secret-value'}},
		{'2': {'email': 'x', 'password': 'secret-value', 'provider': 'other'}},
		{'2': {'email': 'x', 'password': 'secret-value', 'name': None}},
	],
)
def test_invalid_overrides_fail_without_exposing_credentials(monkeypatch, base_accounts, capsys, override):
	monkeypatch.setenv('ANYROUTER_ACCOUNT_OVERRIDES', json.dumps(override))
	assert load_accounts_config() is None
	assert 'secret-value' not in capsys.readouterr().out


def test_no_overrides_preserves_existing_accounts(base_accounts):
	accounts = load_accounts_config()
	assert accounts is not None
	assert accounts[0].has_login_credentials()
	assert not accounts[1].has_login_credentials()


def test_appended_accounts_are_sorted_without_replacing_existing_accounts(monkeypatch, base_accounts):
	monkeypatch.setenv(
		'ANYROUTER_ACCOUNT_OVERRIDES',
		json.dumps(
			{
				'4': {'name': 'fourth', 'email': 'fourth@example.com', 'password': 'fourth-password'},
				'2': {'email': 'updated@example.com', 'password': 'updated-password'},
				'3': {'name': 'third', 'email': 'third@example.com', 'password': 'third-password'},
			}
		),
	)
	accounts = load_accounts_config()
	assert accounts is not None
	assert len(accounts) == 4
	assert accounts[0].email == 'first@example.com'
	assert accounts[1].email == 'updated@example.com'
	assert accounts[2].email == 'third@example.com'
	assert accounts[3].email == 'fourth@example.com'
	assert accounts[2].provider == 'anyrouter'
	assert accounts[3].has_login_credentials()
