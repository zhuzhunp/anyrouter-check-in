import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

import checkin
from utils.browser import BrowserLoginResult, verify_browser_login
from utils.config import AccountConfig, AppConfig, load_accounts_config


@pytest.mark.parametrize('token', ['test-access-token', 'Bearer test-access-token'])
def test_bearer_token_sent_to_new_endpoint(monkeypatch, token):
	provider = AppConfig.load_from_env().providers['anyrouter']
	requests = []

	def handler(request):
		requests.append(request)
		assert request.headers['Authorization'] == 'Bearer test-access-token'
		if request.method == 'POST':
			assert request.url.path == '/api/user/checkin'
			assert request.content == b''
			assert request.headers['Referer'] == 'https://anyrouter.top/profile'
			return httpx.Response(200, json={'success': True, 'data': {}})
		return httpx.Response(200, json={'success': True, 'data': {'quota': 500000}})

	real_client = httpx.Client
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handler)))
	account = AccountConfig(cookies=None, access_token=token)
	success, before, after = checkin.run_check_in_requests({}, account, 'test', provider)
	assert before is not None and after is not None
	assert success and before['success'] and after['success']
	assert len(requests) == 3


@pytest.mark.parametrize(
	('status', 'payload', 'expected'),
	[
		(200, {'success': True}, True),
		(200, {'success': False, 'code': 0, 'message': 'expired'}, False),
		(200, {'success': False, 'message': '今日已签到'}, True),
		(409, {'success': False, 'message': 'already checked in'}, True),
		(401, {'message': 'already checked'}, False),
		(403, {'message': 'forbidden'}, False),
		(500, {'success': True}, False),
		(200, {'ret': 1}, True),
		(200, {'code': 0}, True),
		(200, [], False),
		(200, None, False),
	],
)
def test_checkin_response_handling(status, payload, expected):
	with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(status, json=payload))) as client:
		provider = AppConfig.load_from_env().providers['anyrouter']
		assert checkin.execute_check_in(client, 'test', provider, {}) is expected


def test_waf_html_containing_success_is_not_success():
	with httpx.Client(
		transport=httpx.MockTransport(lambda r: httpx.Response(200, text='<script>success</script>'))
	) as client:
		provider = AppConfig.load_from_env().providers['anyrouter']
		assert not checkin.execute_check_in(client, 'test', provider, {})


@pytest.mark.parametrize('token', ['', '  ', 123, 'a\nb'])
def test_invalid_token_configuration_is_rejected(monkeypatch, token):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'access_token': token}]))
	assert load_accounts_config() is None


def test_token_account_needs_no_api_user_or_cookies(monkeypatch):
	monkeypatch.setenv('ANYROUTER_ACCOUNTS', json.dumps([{'access_token': 'test-access-token'}]))
	accounts = load_accounts_config()
	assert accounts is not None
	assert accounts[0].access_token == 'test-access-token'
	assert accounts[0].api_user is None
	assert 'test-access-token' not in repr(accounts[0])


@pytest.mark.asyncio
async def test_token_only_account_reaches_http_requests(monkeypatch):
	monkeypatch.setattr(checkin, 'prepare_cookies', AsyncMock(return_value={}))
	run_requests = MagicMock(return_value=(True, None, None))
	monkeypatch.setattr(checkin, 'run_check_in_requests', run_requests)
	assert (
		await checkin.check_in_account(
			AccountConfig(cookies=None, access_token='test-token'), 0, AppConfig.load_from_env()
		)
	)[0]
	assert run_requests.call_args.kwargs['access_token_override'] == 'test-token'


@pytest.mark.asyncio
async def test_fresh_browser_auth_takes_priority(monkeypatch):
	monkeypatch.setattr(
		checkin,
		'login_with_credentials',
		AsyncMock(
			return_value=BrowserLoginResult(
				cookies={},
				api_user='123',
				access_token='fresh-token',
			)
		),
	)
	run_requests = MagicMock(return_value=(True, None, None))
	monkeypatch.setattr(checkin, 'run_check_in_requests', run_requests)
	account = AccountConfig(cookies=None, email='a@example.com', password='password', access_token='stale-token')
	assert (await checkin.check_in_account(account, 0, AppConfig.load_from_env()))[0]
	assert run_requests.call_args.kwargs['access_token_override'] == 'fresh-token'


@pytest.mark.asyncio
async def test_login_verification_captures_only_verified_same_origin_auth():
	page = MagicMock()
	page.url = 'https://anyrouter.top/console'
	page.wait_for_load_state = AsyncMock()
	auth_headers: dict[str, str] = {}

	async def goto(*args, **kwargs):
		callback = page.on.call_args.args[1]
		for url, success, token in [
			('https://other.example/api/user/self', True, 'foreign-token'),
			('https://anyrouter.top/api/user/self', False, 'rejected-token'),
			('https://anyrouter.top/api/user/self', True, 'verified-token'),
		]:
			response = MagicMock(url=url, status=200)
			response.json = AsyncMock(return_value={'success': success, 'data': {'id': 123}})
			response.request.all_headers = AsyncMock(return_value={'authorization': f'Bearer {token}'})
			await callback(response)
			if token != 'verified-token':
				assert auth_headers == {}

	page.goto = AsyncMock(side_effect=goto)
	profile = await verify_browser_login(page, page.url, 1000, auth_headers=auth_headers)
	assert profile == {'id': 123}
	assert auth_headers == {'Authorization': 'Bearer verified-token'}
	page.remove_listener.assert_called_once()


def test_cookie_only_provider_keeps_legacy_auth(monkeypatch):
	provider = AppConfig.load_from_env().providers['agentrouter']

	def handler(request):
		assert 'Authorization' not in request.headers
		assert request.headers['new-api-user'] == '123'
		assert 'session=legacy-session' in request.headers['Cookie']
		return httpx.Response(200, json={'success': True, 'data': {'quota': 500000}})

	real_client = httpx.Client
	monkeypatch.setattr(checkin.httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handler)))
	account = AccountConfig(cookies={'session': 'legacy-session'}, api_user='123', provider='agentrouter')
	assert checkin.run_check_in_requests({'session': 'legacy-session'}, account, 'legacy', provider)[0]
