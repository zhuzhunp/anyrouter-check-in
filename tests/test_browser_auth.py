from unittest.mock import AsyncMock, MagicMock

import pytest

import checkin
from utils.browser import BrowserAuthCapture, is_logged_in, verify_browser_login
from utils.config import AppConfig, ProviderConfig


def response(url, payload, status=200):
	result = MagicMock(url=url, status=status)
	result.json = AsyncMock(return_value=payload)
	result.request.all_headers = AsyncMock(return_value={})
	return result


def auth_bundle(token='fresh-token', user=None):
	return {'success': True, 'data': {'access_token': token, 'user': user or {'id': 123, 'username': 'test'}}}


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/api/user/auth/refresh', '/api/user/login', '/api/user/login/2fa'])
async def test_auth_bundle_is_captured_without_user_self(path):
	page = MagicMock()
	capture = BrowserAuthCapture(page, 'https://anyrouter.top')
	await capture.on_response(response('https://anyrouter.top' + path, auth_bundle()))
	headers: dict[str, str] = {}
	profile = await verify_browser_login(
		page, 'https://anyrouter.top/dashboard/overview', 1000, auth_capture=capture, auth_headers=headers
	)
	assert profile is not None
	assert profile['id'] == 123
	assert headers == {'Authorization': 'Bearer fresh-token'}
	page.goto.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
	('url', 'payload', 'status'),
	[
		('https://other.example/api/user/auth/refresh', auth_bundle(), 200),
		('https://anyrouter.top/api/user/auth/refresh', auth_bundle(), 401),
		('https://anyrouter.top/api/user/auth/refresh', {'success': False, 'data': auth_bundle()['data']}, 200),
		('https://anyrouter.top/api/user/auth/refresh', {'success': True, 'data': {'user': {'id': 123}}}, 200),
		('https://anyrouter.top/api/user/auth/refresh', {'success': True, 'data': {'access_token': 'x'}}, 200),
		('https://anyrouter.top/api/user/auth/refresh', auth_bundle(token=' '), 200),
		('https://anyrouter.top/api/user/checkin', auth_bundle(), 200),
		('https://anyrouter.top/api/user/auth/refresh-extra', auth_bundle(), 200),
	],
)
async def test_rejected_or_unrelated_responses_do_not_verify_login(url, payload, status):
	capture = BrowserAuthCapture(MagicMock(), 'https://anyrouter.top')
	await capture.on_response(response(url, payload, status))
	assert capture.profile is None
	assert capture.access_token is None
	assert not capture.verified.is_set()


@pytest.mark.asyncio
async def test_latest_successful_refresh_replaces_login_token():
	capture = BrowserAuthCapture(MagicMock(), 'https://anyrouter.top')
	await capture.on_response(response('https://anyrouter.top/api/user/login', auth_bundle('initial-token')))
	await capture.on_response(response('https://anyrouter.top/api/user/auth/refresh', auth_bundle('rotated-token')))
	assert capture.access_token == 'rotated-token'


@pytest.mark.asyncio
@pytest.mark.parametrize(
	('path', 'expected'),
	[
		('/dashboard/overview', True),
		('/profile', True),
		('/console', True),
		('/console/log', True),
		('/sign-in', False),
		('/login', False),
		('/dashboard-fake', False),
		('/sign-in?redirect=/dashboard', False),
	],
)
async def test_login_flow_recognizes_new_and_legacy_paths(path, expected):
	assert await is_logged_in(MagicMock(url='https://anyrouter.top' + path)) is expected


@pytest.mark.asyncio
async def test_auth_observer_starts_before_navigation_and_avoids_relogin(monkeypatch):
	page = MagicMock(url='https://anyrouter.top/dashboard/overview')
	context = MagicMock()
	context.new_page = AsyncMock(return_value=page)
	context.cookies = AsyncMock(return_value=[])
	context.close = AsyncMock()

	def remove_listener(*args):
		# CloakBrowser 拒绝在 context.close 后访问 page；必须先移除监听器。
		assert context.close.await_count == 0

	page.remove_listener.side_effect = remove_listener
	monkeypatch.setattr(checkin, 'launch_login_context', AsyncMock(return_value=context))
	monkeypatch.setattr(checkin, 'prepare_browser_page', AsyncMock())

	async def navigate(*args, **kwargs):
		# 模拟页面初始加载通过 refresh 恢复会话；不会产生 /api/user/self 请求。
		page.on.assert_called_once()
		await page.on.call_args.args[1](response('https://anyrouter.top/api/user/auth/refresh', auth_bundle()))

	monkeypatch.setattr(checkin, 'navigate_login_page', navigate)
	login_form = AsyncMock()
	monkeypatch.setattr(checkin, 'login_with_email_form', login_form)
	provider = AppConfig.load_from_env().providers['anyrouter']
	result = await checkin.login_with_credentials('test', provider, 'anyrouter', 'test@example.com', 'password')
	assert result is not None
	assert result.api_user == '123'
	assert result.access_token == 'Bearer fresh-token'
	assert result.cookies == {}
	login_form.assert_not_called()
	page.remove_listener.assert_called_once()
	context.close.assert_awaited_once()


def test_provider_routes_follow_new_anyrouter_and_preserve_legacy_defaults(monkeypatch):
	monkeypatch.delenv('PROVIDERS', raising=False)
	config = AppConfig.load_from_env()
	assert config.providers['anyrouter'].login_path == '/sign-in'
	assert config.providers['anyrouter'].logged_in_path == '/dashboard/overview'
	assert config.providers['agentrouter'].logged_in_path == '/console'
	assert ProviderConfig.from_dict('custom', {'domain': 'https://example.com'}).logged_in_path == '/console'
	assert (
		ProviderConfig.from_dict(
			'anyrouter', {'domain': 'https://anyrouter.top'}, defaults=config.providers['anyrouter']
		).logged_in_path
		== '/dashboard/overview'
	)


@pytest.mark.asyncio
async def test_login_error_removes_observer_before_closing_context(monkeypatch):
	page = MagicMock()
	context = MagicMock()
	context.new_page = AsyncMock(return_value=page)
	context.close = AsyncMock()

	def remove_listener(*args):
		assert context.close.await_count == 0

	page.remove_listener.side_effect = remove_listener
	monkeypatch.setattr(checkin, 'launch_login_context', AsyncMock(return_value=context))
	monkeypatch.setattr(checkin, 'prepare_browser_page', AsyncMock())
	monkeypatch.setattr(checkin, 'navigate_login_page', AsyncMock(side_effect=TimeoutError('navigation failed')))
	monkeypatch.setattr(checkin, 'save_login_screenshot', AsyncMock())
	provider = AppConfig.load_from_env().providers['anyrouter']
	assert await checkin.login_with_credentials('test', provider, 'anyrouter', 'test@example.com', 'password') is None
	page.remove_listener.assert_called_once()
	context.close.assert_awaited_once()
