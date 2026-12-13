import os
import importlib.util
import datetime
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from werkzeug.security import generate_password_hash


def load_test_app():
    """Import Flask with temporary synthetic configuration, then restore env."""
    test_environment = {
        'APP_ENV': 'development',
        'DATABASE_URL': 'postgresql://test:test@localhost/test',
        'JWT_SECRET_KEY': 'unit-test-jwt-secret-not-for-use',
        'GEMINI_API_KEY': 'unit-test-gemini-key-not-for-use',
    }
    app_path = Path(__file__).resolve().parents[1] / 'app.py'
    spec = importlib.util.spec_from_file_location('fintracker_test_app', app_path)
    module = importlib.util.module_from_spec(spec)
    mock_client = Mock()
    client_factory = Mock(return_value=mock_client)
    with patch.dict(os.environ, test_environment), patch(
        'google.genai.Client', client_factory
    ):
        spec.loader.exec_module(module)
    module._test_gemini_client_factory = client_factory
    return module


fintracker_app = None


def setUpModule():
    global fintracker_app
    fintracker_app = load_test_app()


class FakeCursor:
    def __init__(self, total=123.45, categories=None):
        self.total = total
        self.categories = categories or [('Food', 78.90)]
        self.queries = []
        self.closed = False
        self.rate_count = 1
        self.rate_reset = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=60)

    def execute(self, query, params=None):
        self.queries.append((query, params))

    def fetchone(self):
        if self.queries and 'returning request_count' in self.queries[-1][0].lower():
            return (self.rate_count, self.rate_reset)
        return (self.total,)

    def fetchall(self):
        return self.categories

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False
        self.commit_count = 0

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True

    def commit(self):
        self.commit_count += 1


class ChatEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = fintracker_app.app.test_client()
        self.user_id = 'synthetic-user-42'
        with fintracker_app.app.app_context():
            self.token = fintracker_app.create_access_token(identity=self.user_id)
        self.authorization = {'Authorization': f'Bearer {self.token}'}
        self.cursor = FakeCursor()
        self.connection = FakeConnection(self.cursor)
        self.db_patch = patch.object(fintracker_app, 'db', return_value=self.connection)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)

    def _post(self, message='Which category should I review?'):
        return self.client.post(
            '/chat',
            json={'message': message},
            headers=self.authorization,
        )

    def test_success_uses_model_prompt_and_expected_response(self):
        model_response = Mock()
        model_response.text = 'Food is your largest listed category.'
        with patch.object(
            fintracker_app.gemini_client.models,
            'generate_content',
            return_value=model_response,
        ) as generate_content:
            response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'reply': 'Food is your largest listed category.'})
        generate_content.assert_called_once()
        kwargs = generate_content.call_args.kwargs
        self.assertEqual(kwargs['model'], 'gemini-3.5-flash-lite')
        self.assertIn('Which category should I review?', kwargs['contents'])
        self.assertIn('123.45', kwargs['contents'])
        self.assertIn('Food (', kwargs['contents'])

    def test_monthly_spending_queries_use_authenticated_jwt_identity(self):
        model_response = Mock()
        model_response.text = 'Synthetic summary.'
        with patch.object(
            fintracker_app.gemini_client.models,
            'generate_content',
            return_value=model_response,
        ):
            response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.cursor.queries), 3)
        rate_query, rate_params = self.cursor.queries[0]
        normalized_rate_query = rate_query.lower()
        self.assertIn('with request_clock as materialized', normalized_rate_query)
        self.assertEqual(normalized_rate_query.count('clock_timestamp()'), 1)
        self.assertNotIn('current_timestamp', normalized_rate_query)
        self.assertIn('insert into chat_rate_limits', normalized_rate_query)
        self.assertIn('on conflict (user_id) do update', normalized_rate_query)
        self.assertEqual(normalized_rate_query.count('%s'), 5)
        self.assertEqual(rate_params[0], self.user_id)
        self.assertNotIn(self.user_id, rate_query)
        monthly_queries = [
            item for item in self.cursor.queries
            if 'from transactions' in item[0].lower()
        ]
        self.assertEqual(len(monthly_queries), 2)
        current_date = fintracker_app.datetime.date.today()
        for query, params in monthly_queries:
            normalized_query = query.lower()
            self.assertIn('extract(month from', normalized_query)
            self.assertIn('extract(year from', normalized_query)
            self.assertEqual(query.count('%s'), 3)
            self.assertNotIn(self.user_id, query)
            self.assertEqual(params, (self.user_id, current_date.month, current_date.year))
        self.assertEqual(
            [params for _query, params in monthly_queries],
            [
                (self.user_id, current_date.month, current_date.year),
                (self.user_id, current_date.month, current_date.year),
            ],
        )

    def test_successful_chat_closes_cursor_and_connection(self):
        with patch.object(
            fintracker_app.gemini_client.models,
            'generate_content',
            return_value=Mock(text='Synthetic successful response.'),
        ):
            response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'reply': 'Synthetic successful response.'})
        self.assertTrue(self.cursor.closed)
        self.assertTrue(self.connection.closed)
        self.assertEqual(self.connection.commit_count, 2)

    def test_chat_uses_sdk_level_request_timeout(self):
        self.assertEqual(fintracker_app.GEMINI_REQUEST_TIMEOUT_MS, 8000)
        fintracker_app._test_gemini_client_factory.assert_called_once()
        kwargs = fintracker_app._test_gemini_client_factory.call_args.kwargs
        self.assertEqual(kwargs['api_key'], 'unit-test-gemini-key-not-for-use')
        self.assertEqual(kwargs['http_options'].timeout, 8000)

    def test_chat_rate_limit_returns_429_before_financial_queries_or_gemini(self):
        self.cursor.rate_count = fintracker_app.CHAT_RATE_LIMIT_REQUESTS + 1
        with patch.object(
            fintracker_app.gemini_client.models, 'generate_content'
        ) as generate_content:
            response = self._post()

        self.assertEqual(response.status_code, 429)
        self.assertEqual(
            response.get_json(),
            {'reply': 'Too many chat requests. Please wait before trying again.'},
        )
        self.assertTrue(response.headers['Retry-After'].isdigit())
        self.assertEqual(len(self.cursor.queries), 1)
        self.assertEqual(self.cursor.queries[0][1][0], self.user_id)
        generate_content.assert_not_called()
        self.assertEqual(self.connection.commit_count, 1)

    def test_production_rejects_missing_empty_and_whitespace_api_keys(self):
        with patch.object(fintracker_app, 'is_production', True):
            for api_key in (None, '', '   ', '\t\n'):
                with self.subTest(api_key='missing' if api_key is None else 'blank'):
                    with patch.dict(os.environ, {}, clear=False):
                        if api_key is None:
                            os.environ.pop('GEMINI_API_KEY', None)
                        else:
                            os.environ['GEMINI_API_KEY'] = api_key
                        with self.assertRaisesRegex(
                            RuntimeError,
                            'GEMINI_API_KEY is required when APP_ENV=production\\.',
                        ) as raised:
                            fintracker_app._load_gemini_api_key()
                    self.assertNotIn('unit-test-gemini-key-not-for-use', str(raised.exception))

    def test_development_allows_missing_api_key_and_strips_configured_key(self):
        with patch.object(fintracker_app, 'is_production', False):
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('GEMINI_API_KEY', None)
                self.assertIsNone(fintracker_app._load_gemini_api_key())
            with patch.dict(os.environ, {'GEMINI_API_KEY': '  synthetic-key  '}):
                self.assertEqual(fintracker_app._load_gemini_api_key(), 'synthetic-key')

    def test_provider_exception_returns_fallback_and_logs_only_safe_fields(self):
        question = 'synthetic private question marker'
        secret_marker = 'synthetic-secret-marker'

        class ProviderFailure(Exception):
            code = 503
            status = 'UNAVAILABLE'

        with patch.object(
            fintracker_app.gemini_client.models,
            'generate_content',
            side_effect=ProviderFailure(f'{secret_marker} {question} 987654.32'),
        ), self.assertLogs(fintracker_app.app.logger, level='ERROR') as captured:
            response = self._post(question)

        self.assertEqual(response.status_code, 200)
        self.assertIn('circuits are a bit busy', response.get_json()['reply'])
        logged = '\n'.join(captured.output)
        self.assertIn('endpoint=chat', logged)
        self.assertIn('exception_class=ProviderFailure', logged)
        self.assertIn('provider_http_status=503', logged)
        self.assertIn('provider_error_code=UNAVAILABLE', logged)
        for private_value in (question, secret_marker, '987654.32', self.token, 'unit-test-gemini-key-not-for-use'):
            self.assertNotIn(private_value, logged)

    def test_empty_and_missing_response_text_return_fallback(self):
        responses = [
            Mock(text='   '), Mock(text=None), Mock(text=42), object(),
            Mock(text='x' * (fintracker_app.MAX_CHAT_RESPONSE_LENGTH + 1)),
        ]
        for model_response in responses:
            with self.subTest(response=model_response), patch.object(
                fintracker_app.gemini_client.models,
                'generate_content',
                return_value=model_response,
            ):
                response = self._post()
            self.assertEqual(response.status_code, 200)
            self.assertIn('circuits are a bit busy', response.get_json()['reply'])

    def test_jwt_authentication_remains_required(self):
        with patch.object(fintracker_app.gemini_client.models, 'generate_content') as generate_content:
            missing = self.client.post('/chat', json={'message': 'synthetic question'})
            invalid = self.client.post(
                '/chat',
                json={'message': 'synthetic question'},
                headers={'Authorization': 'Bearer invalid-token'},
            )

        self.assertEqual(missing.status_code, 401)
        self.assertEqual(invalid.status_code, 422)
        generate_content.assert_not_called()

    def test_database_financial_context_and_question_are_not_logged(self):
        question = 'synthetic-private-question-marker'
        with patch.object(
            fintracker_app.gemini_client.models,
            'generate_content',
            side_effect=RuntimeError('synthetic-secret error detail'),
        ), self.assertLogs(fintracker_app.app.logger, level='ERROR') as captured:
            response = self._post(question)

        self.assertEqual(response.status_code, 200)
        logged = '\n'.join(captured.output)
        for private_value in (question, '123.45', '78.9', self.token, 'unit-test-gemini-key-not-for-use', 'synthetic-secret error detail'):
            self.assertNotIn(private_value, logged)

    def test_chat_without_configured_client_returns_safe_fallback(self):
        with patch.object(fintracker_app, 'gemini_client', None), self.assertLogs(
            fintracker_app.app.logger, level='ERROR'
        ) as captured:
            response = self._post()

        self.assertEqual(response.status_code, 200)
        self.assertIn('circuits are a bit busy', response.get_json()['reply'])
        self.assertIn('exception_class=GeminiResponseUnavailable', '\n'.join(captured.output))

    def test_invalid_chat_json_and_messages_are_rejected_before_database_or_gemini(self):
        requests = [
            {'data': 'not-json', 'content_type': 'application/json'},
            {'json': []},
            {'json': {}},
            {'json': {'message': None}},
            {'json': {'message': 12}},
            {'json': {'message': '   '}},
            {'json': {'message': 'x' * (fintracker_app.MAX_CHAT_MESSAGE_LENGTH + 1)}},
        ]
        with patch.object(fintracker_app, 'db') as database, patch.object(
            fintracker_app.gemini_client.models, 'generate_content'
        ) as generate_content:
            for request_kwargs in requests:
                with self.subTest(request=request_kwargs):
                    response = self.client.post(
                        '/chat',
                        headers=self.authorization,
                        **request_kwargs,
                    )
                    self.assertEqual(response.status_code, 400)
            database.assert_not_called()
            generate_content.assert_not_called()

    def test_oversized_request_body_returns_json_413_without_database_or_gemini(self):
        with patch.object(fintracker_app, 'db') as database, patch.object(
            fintracker_app.gemini_client.models, 'generate_content'
        ) as generate_content:
            response = self.client.post(
                '/chat',
                data='x' * (fintracker_app.app.config['MAX_CONTENT_LENGTH'] + 1),
                content_type='application/json',
                headers=self.authorization,
            )

        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.get_json(), {'reply': 'Request body is too large.'})
        database.assert_not_called()
        generate_content.assert_not_called()

    def test_chat_message_at_maximum_length_is_accepted(self):
        expected_reply = 'Safe mocked answer.'
        message = 'x' * fintracker_app.MAX_CHAT_MESSAGE_LENGTH
        with patch.object(
            fintracker_app.gemini_client.models,
            'generate_content',
            return_value=Mock(text=expected_reply),
        ) as generate_content:
            response = self._post(message)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'reply': expected_reply})
        generate_content.assert_called_once()

    def test_cursor_creation_failure_is_handled_and_connection_is_closed(self):
        class CursorCreationFailureConnection:
            closed = False

            def cursor(self):
                raise RuntimeError('synthetic cursor creation failure')

            def close(self):
                self.closed = True

        connection = CursorCreationFailureConnection()
        with patch.object(fintracker_app, 'db', return_value=connection), self.assertLogs(
            fintracker_app.app.logger, level='ERROR'
        ) as captured:
            response = self._post()

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.get_json(),
            {'reply': 'Sorry, I am having trouble connecting to your bank vault right now!'},
        )
        self.assertTrue(connection.closed)
        logged = '\n'.join(captured.output)
        self.assertIn('FinBot database operation failed.', logged)
        self.assertNotIn('Unhandled application error.', logged)
        self.assertNotIn('Gemini request failed', logged)
        self.assertNotIn('synthetic cursor creation failure', logged)

    def test_profile_cursor_creation_failure_closes_connection_without_masking_error(self):
        class CursorCreationFailureConnection:
            closed = False

            def cursor(self):
                raise RuntimeError('synthetic profile cursor creation failure')

            def close(self):
                self.closed = True

        connection = CursorCreationFailureConnection()
        with patch.object(fintracker_app, 'db', return_value=connection), self.assertLogs(
            fintracker_app.app.logger, level='ERROR'
        ) as captured:
            response = self.client.get('/profile', headers=self.authorization)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.get_json(),
            {'message': 'Server error. Please try again.'},
        )
        self.assertTrue(connection.closed)
        logged = '\n'.join(captured.output)
        self.assertIn('Profile database operation failed.', logged)
        self.assertNotIn('Unhandled application error.', logged)
        self.assertNotIn('synthetic profile cursor creation failure', logged)


class AuthenticationAndTransactionValidationTests(unittest.TestCase):
    def setUp(self):
        self.client = fintracker_app.app.test_client()
        self.user_id = '404'
        with fintracker_app.app.app_context():
            self.token = fintracker_app.create_access_token(identity=self.user_id)
        self.headers = {'Authorization': f'Bearer {self.token}'}

    def test_registration_and_login_reject_malformed_or_non_object_json(self):
        for endpoint in ('/register', '/login'):
            for request_kwargs in (
                {'data': 'not-json', 'content_type': 'application/json'},
                {'json': []},
                {'json': None},
            ):
                with self.subTest(endpoint=endpoint, request=request_kwargs), patch.object(
                    fintracker_app, 'db'
                ) as database:
                    response = self.client.post(endpoint, **request_kwargs)
                self.assertEqual(response.status_code, 400)
                self.assertIn('message', response.get_json())
                database.assert_not_called()

    def test_registration_validates_field_types_and_database_lengths(self):
        invalid_bodies = [
            {'email': 7, 'username': 'user', 'password': 'password'},
            {'email': 'person@example.test', 'username': ['user'], 'password': 'password'},
            {'email': 'person@example.test', 'username': 'user', 'password': 123},
            {'email': 'e' * 101, 'username': 'user', 'password': 'password'},
            {'email': 'person@example.test', 'username': 'u' * 51, 'password': 'password'},
            {'email': 'person@example.test', 'username': 'user', 'password': 'p' * 1025},
        ]
        with patch.object(fintracker_app, 'db') as database:
            for body in invalid_bodies:
                with self.subTest(body=body):
                    response = self.client.post('/register', json=body)
                    self.assertEqual(response.status_code, 400)
        database.assert_not_called()

    def test_registration_hashes_password_before_insert(self):
        class Cursor:
            closed = False

            def __init__(self):
                self.calls = []

            def execute(self, query, params=None):
                self.calls.append((query, params))

            def fetchone(self):
                return None

            def close(self):
                self.closed = True

        cursor = Cursor()

        class Connection:
            closed = False

            def __init__(self):
                self.commits = 0

            def cursor(self, **_kwargs):
                return cursor

            def commit(self):
                self.commits += 1

            def close(self):
                self.closed = True

        connection = Connection()
        with patch.object(fintracker_app, 'db', return_value=connection):
            response = self.client.post(
                '/register',
                json={
                    'email': ' synthetic@example.test ',
                    'username': ' Synthetic User ',
                    'password': 'synthetic password',
                },
            )

        self.assertEqual(response.status_code, 201)
        insert_query, insert_params = cursor.calls[1]
        self.assertIn('%s', insert_query)
        self.assertEqual(insert_params[:2], ('Synthetic User', 'synthetic@example.test'))
        self.assertNotEqual(insert_params[2], 'synthetic password')
        self.assertTrue(fintracker_app.check_password_hash(insert_params[2], 'synthetic password'))
        self.assertEqual(connection.commits, 1)
        self.assertTrue(cursor.closed)
        self.assertTrue(connection.closed)

    def test_login_valid_credentials_return_jwt_and_wrong_password_is_rejected(self):
        password_hash = generate_password_hash('synthetic password')
        cursor = Mock()
        cursor.closed = False
        cursor.execute.return_value = None
        cursor.fetchone.return_value = {
            'user_id': 17,
            'email': 'synthetic@example.test',
            'passhash': password_hash,
        }
        connection = Mock()
        connection.closed = False
        connection.cursor.return_value = cursor
        with patch.object(fintracker_app, 'db', return_value=connection):
            valid = self.client.post(
                '/login', json={'email': 'synthetic@example.test', 'password': 'synthetic password'}
            )
            wrong = self.client.post(
                '/login', json={'email': 'synthetic@example.test', 'password': 'wrong password'}
            )

        self.assertEqual(valid.status_code, 200)
        self.assertIn('access_token', valid.get_json())
        self.assertEqual(valid.get_json()['user_id'], 17)
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(wrong.get_json(), {'message': 'Invalid credentials.'})

    def test_invalid_expired_and_missing_jwts_are_rejected_before_db_access(self):
        with fintracker_app.app.app_context():
            expired = fintracker_app.create_access_token(
                identity=self.user_id,
                expires_delta=datetime.timedelta(seconds=-1),
            )
        with patch.object(fintracker_app, 'db') as database:
            missing = self.client.get('/gettransactions')
            invalid = self.client.get('/gettransactions', headers={'Authorization': 'Bearer invalid'})
            expired_response = self.client.get(
                '/gettransactions', headers={'Authorization': f'Bearer {expired}'}
            )

        self.assertEqual(missing.status_code, 401)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(expired_response.status_code, 401)
        database.assert_not_called()

    def test_recent_transactions_query_uses_only_the_authenticated_user(self):
        cursor = Mock()
        cursor.closed = False
        cursor.fetchall.return_value = []
        connection = Mock()
        connection.closed = False
        connection.cursor.return_value = cursor
        with patch.object(fintracker_app, 'db', return_value=connection):
            response = self.client.get('/gettransactions', headers=self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), [])
        query, params = cursor.execute.call_args.args
        self.assertIn('t.user_id=%s', query)
        self.assertNotIn(self.user_id, query)
        self.assertEqual(params, (int(self.user_id),))

    def test_transaction_input_rejections_do_not_open_a_connection(self):
        invalid_bodies = [
            [],
            {},
            {'category_id': 1},
            {'category_id': 'wrong', 'amount': 1},
            {'category_id': 1, 'amount': -1},
            {'category_id': 1, 'amount': 'NaN'},
            {'category_id': 1, 'amount': '1.234'},
            {'category_id': 1, 'amount': '1e-10000'},
            {'category_id': 2147483648, 'amount': 1},
            {'category_id': 1, 'amount': 1, 'time_details': 'not-a-date'},
        ]
        with patch.object(fintracker_app, 'db') as database:
            for body in invalid_bodies:
                with self.subTest(body=body):
                    response = self.client.post(
                        '/addtransactions', json=body, headers=self.headers
                    )
                    self.assertEqual(response.status_code, 400)
        database.assert_not_called()

    def test_unknown_transaction_category_rolls_back_without_insert(self):
        class Cursor:
            closed = False

            def __init__(self):
                self.calls = []

            def execute(self, query, params=None):
                self.calls.append((query, params))

            def fetchone(self):
                return None

            def close(self):
                self.closed = True

        cursor = Cursor()

        class Connection:
            closed = False

            def __init__(self):
                self.rollbacks = 0

            def cursor(self):
                return cursor

            def rollback(self):
                self.rollbacks += 1

            def close(self):
                self.closed = True

        connection = Connection()
        with patch.object(fintracker_app, 'db', return_value=connection):
            response = self.client.post(
                '/addtransactions',
                json={'category_id': 999999, 'amount': '27.43'},
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(cursor.calls), 1)
        self.assertIn('category_id = %s', cursor.calls[0][0])
        self.assertEqual(cursor.calls[0][1], (999999,))
        self.assertEqual(connection.rollbacks, 1)
        self.assertTrue(cursor.closed)
        self.assertTrue(connection.closed)

    def test_decimal_transaction_insert_uses_jwt_user_and_commits(self):
        class Cursor:
            closed = False

            def __init__(self):
                self.calls = []

            def execute(self, query, params=None):
                self.calls.append((query, params))

            def fetchone(self):
                if len(self.calls) == 1:
                    return (1,)
                return (987,)

            def close(self):
                self.closed = True

        cursor = Cursor()

        class Connection:
            closed = False

            def __init__(self):
                self.commits = 0

            def cursor(self):
                return cursor

            def commit(self):
                self.commits += 1

            def close(self):
                self.closed = True

        connection = Connection()
        with patch.object(fintracker_app, 'db', return_value=connection):
            response = self.client.post(
                '/addtransactions',
                json={'category_id': 1, 'amount': '27.43'},
                headers=self.headers,
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json()['transaction_id'], 987)
        query, params = cursor.calls[1]
        self.assertIn('%s', query)
        self.assertEqual(params[0], self.user_id)
        self.assertEqual(str(params[2]), '27.43')
        self.assertEqual(connection.commits, 1)
        self.assertTrue(cursor.closed)
        self.assertTrue(connection.closed)


class AccountDeletionCleanupTests(unittest.TestCase):
    def setUp(self):
        self.client = fintracker_app.app.test_client()
        self.user_id = 'synthetic-delete-user-73'
        with fintracker_app.app.app_context():
            self.token = fintracker_app.create_access_token(identity=self.user_id)
        self.headers = {'Authorization': f'Bearer {self.token}'}

    def test_delete_account_removes_owned_rows_in_order_and_commits(self):
        cursor = Mock()
        cursor.closed = False
        connection = Mock()
        connection.closed = False
        connection.cursor.return_value = cursor

        with patch.object(fintracker_app, 'db', return_value=connection):
            response = self.client.delete('/delete-account', headers=self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [call.args for call in cursor.execute.call_args_list],
            [
                ('delete from transactions where user_id = %s', (self.user_id,)),
                ('delete from accounts where user_id = %s', (self.user_id,)),
                ('delete from users where user_id = %s', (self.user_id,)),
            ],
        )
        connection.commit.assert_called_once_with()
        connection.rollback.assert_not_called()
        cursor.close.assert_called_once_with()
        connection.close.assert_called_once_with()

    def test_delete_account_rolls_back_query_failure_and_closes_resources(self):
        cursor = Mock()
        cursor.closed = False
        cursor.execute.side_effect = RuntimeError('synthetic deletion failure')
        connection = Mock()
        connection.closed = False
        connection.cursor.return_value = cursor

        with patch.object(fintracker_app, 'db', return_value=connection), self.assertLogs(
            fintracker_app.app.logger, level='ERROR'
        ) as captured:
            response = self.client.delete('/delete-account', headers=self.headers)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json(), {'message': 'Server error during deletion.'})
        connection.rollback.assert_called_once_with()
        connection.commit.assert_not_called()
        cursor.close.assert_called_once_with()
        connection.close.assert_called_once_with()
        self.assertIn('Account deletion database operation failed.', '\n'.join(captured.output))
        self.assertNotIn('synthetic deletion failure', '\n'.join(captured.output))

    def test_delete_account_cursor_creation_failure_closes_connection_without_masking_error(self):
        connection = Mock()
        connection.closed = False
        connection.cursor.side_effect = RuntimeError('synthetic cursor creation failure')

        with patch.object(fintracker_app, 'db', return_value=connection), self.assertLogs(
            fintracker_app.app.logger, level='ERROR'
        ) as captured:
            response = self.client.delete('/delete-account', headers=self.headers)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.get_json(), {'message': 'Server error during deletion.'})
        connection.rollback.assert_called_once_with()
        connection.commit.assert_not_called()
        connection.close.assert_called_once_with()
        self.assertIn('Account deletion database operation failed.', '\n'.join(captured.output))
        self.assertNotIn('Unhandled application error.', '\n'.join(captured.output))
        self.assertNotIn('synthetic cursor creation failure', '\n'.join(captured.output))


class BurnRateYearFilteringTests(unittest.TestCase):
    def test_burn_rate_queries_only_current_month_and_year_for_jwt_user(self):
        class BurnRateCursor:
            closed = False

            def __init__(self):
                self.queries = []
                self.fetchall_count = 0

            def execute(self, query, params=None):
                self.queries.append((query, params))

            def fetchall(self):
                self.fetchall_count += 1
                if self.fetchall_count == 1:
                    return [(2, 10.0), (5, 20.0)]
                return [('Food', 20.0), ('Transport', 10.0)]

            def close(self):
                self.closed = True

        class BurnRateConnection:
            closed = False

            def __init__(self, cursor):
                self._cursor = cursor

            def cursor(self):
                return self._cursor

            def close(self):
                self.closed = True

        cursor = BurnRateCursor()
        connection = BurnRateConnection(cursor)
        client = fintracker_app.app.test_client()
        user_id = 'synthetic-burn-rate-user-91'
        with fintracker_app.app.app_context():
            token = fintracker_app.create_access_token(identity=user_id)

        fixed_date = datetime.date(2026, 12, 13)
        mock_datetime = Mock()
        mock_datetime.date.today.return_value = fixed_date
        with patch.object(fintracker_app, 'db', return_value=connection), patch.object(
            fintracker_app, 'datetime', mock_datetime
        ):
            response = client.get(
                '/predict/burn-rate',
                headers={'Authorization': f'Bearer {token}'},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(cursor.queries), 2)
        for query, params in cursor.queries:
            normalized_query = query.lower()
            self.assertIn('extract(month from', normalized_query)
            self.assertIn('extract(year from', normalized_query)
            self.assertEqual(query.count('%s'), 3)
            self.assertNotIn(user_id, query)
            self.assertEqual(
                params,
                (user_id, fixed_date.month, fixed_date.year),
            )
        mock_datetime.date.today.assert_called_once_with()
        self.assertTrue(cursor.closed)
        self.assertTrue(connection.closed)


if __name__ == '__main__':
    unittest.main()
