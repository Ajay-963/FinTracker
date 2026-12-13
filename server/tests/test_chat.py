import os
import importlib.util
import datetime
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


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
    with patch.dict(os.environ, test_environment), patch(
        'google.genai.Client', return_value=mock_client
    ):
        spec.loader.exec_module(module)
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

    def execute(self, query, params=None):
        self.queries.append((query, params))

    def fetchone(self):
        return (self.total,)

    def fetchall(self):
        return self.categories

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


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
        self.assertEqual(len(self.cursor.queries), 2)
        current_date = fintracker_app.datetime.date.today()
        for query, params in self.cursor.queries:
            normalized_query = query.lower()
            self.assertIn('extract(month from', normalized_query)
            self.assertIn('extract(year from', normalized_query)
            self.assertEqual(query.count('%s'), 3)
            self.assertNotIn(self.user_id, query)
            self.assertEqual(params, (self.user_id, current_date.month, current_date.year))
        self.assertEqual(
            [params for _query, params in self.cursor.queries],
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
        responses = [Mock(text='   '), Mock(text=None), Mock(text=42), object()]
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
