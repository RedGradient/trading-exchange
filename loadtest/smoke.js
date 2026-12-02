import { check } from 'k6';
import { randomBytes } from 'k6/crypto';
import exec from 'k6/execution';
import http from 'k6/http';

const api = 'http://app:8000/api';

export const options = {
  scenarios: {
    smoke: {
      executor: 'shared-iterations',
      vus: 1,
      iterations: 1,
      maxDuration: '30s',
      gracefulStop: '0s',
    },
  },
  thresholds: {
    checks: ['rate==1'],
    iterations: ['count==1'],
  },
};

function expect(step, condition, detail = '') {
  if (!check(condition, { [step]: (passed) => passed })) {
    exec.test.abort(detail ? `${step}: ${detail}` : step);
  }
}

function expectStatus(step, response, status) {
  expect(step, response.status === status,
    `expected HTTP ${status}, got ${response.status}${response.error ? ` (${response.error})` : ''}`);
}

export default function () {
  const runId = Array.from(new Uint8Array(randomBytes(8)), (byte) =>
    byte.toString(16).padStart(2, '0')).join('');
  const username = `load-smoke-${runId}`;
  const symbol = `SMOKE-${runId}`;
  const credentials = JSON.stringify({ username, password: `smoke-${runId}` });
  const json = {
    headers: { 'Content-Type': 'application/json' },
    redirects: 0,
    timeout: '5s',
  };

  const registration = http.post(`${api}/auth/register`, credentials, json);
  expectStatus('register test user', registration, 201);
  const userId = registration.json('id');
  expect('registration returns a user ID', Number.isInteger(userId) && userId > 0);

  const login = http.post(`${api}/auth/login`, credentials, json);
  expectStatus('log in', login, 200);
  const accessToken = login.json('access_token');
  expect('login returns an access token', typeof accessToken === 'string' && accessToken.length > 0);
  const authenticated = {
    ...json,
    headers: { ...json.headers, Authorization: `Bearer ${accessToken}` },
  };

  const book = http.get(`${api}/order_book/${symbol}`, json);
  expectStatus('read order book', book, 200);
  expect('test order book is empty',
    book.json('symbol') === symbol && book.json('bids').length === 0 && book.json('asks').length === 0);

  const placement = http.post(`${api}/orders`, JSON.stringify({
    user_id: userId,
    symbol,
    side: 'BUY',
    type: 'LIMIT',
    price: '100',
    quantity: '1',
  }), authenticated);
  expectStatus('place limit order', placement, 201);
  const orderId = placement.json('id');
  expect('placement returns an order ID', Number.isInteger(orderId) && orderId > 0);

  const cancellation = http.post(`${api}/orders/${orderId}/cancel`, null, authenticated);
  expectStatus('cancel limit order', cancellation, 200);
  expect('order was placed open', placement.json('status') === 'OPEN');
  expect('same order was cancelled',
    cancellation.json('id') === orderId && cancellation.json('status') === 'CANCELLED');
}
