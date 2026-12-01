import { check, fail } from 'k6';
import { randomBytes } from 'k6/crypto';
import http from 'k6/http';
import { Counter, Rate, Trend } from 'k6/metrics';

const api = 'http://app:8000/api';
const requestTimeoutSeconds = 60;
const requestOptions = {
  headers: { 'Content-Type': 'application/json' },
  redirects: 0,
  timeout: `${requestTimeoutSeconds}s`,
};
const workloadErrors = new Rate('workload_http_errors');
const workloadDuration = new Trend('workload_http_duration', true);
const workloadRequests = new Counter('workload_http_requests');

function integerOption(name, fallback, minimum, maximum = Number.MAX_SAFE_INTEGER) {
  const value = Number(__ENV[name] ?? fallback);
  if (!Number.isSafeInteger(value) || value < minimum || value > maximum) {
    throw new Error(`${name} must be an integer between ${minimum} and ${maximum}`);
  }
  return value;
}

const rate = integerOption('LOAD_RATE', 10, 1);
const duration = integerOption('LOAD_DURATION', 60, 1);
const bookPercent = integerOption('LOAD_BOOK_PERCENT', 70, 0, 100);
const maxVUs = integerOption('LOAD_MAX_VUS', 50, 1);
const profile = __ENV.LOAD_PROFILE ?? 'steady';
if (profile !== 'steady' && profile !== 'ramp') {
  throw new Error('LOAD_PROFILE must be steady or ramp');
}

const durationPerStep = `${duration}s`;
const arrival = {
  timeUnit: '1s',
  preAllocatedVUs: maxVUs,
  gracefulStop: `${requestTimeoutSeconds}s`,
};
const scenario = profile === 'steady'
  ? { ...arrival, executor: 'constant-arrival-rate', rate, duration: durationPerStep }
  : {
      ...arrival,
      executor: 'ramping-arrival-rate',
      startRate: rate,
      stages: [
        { target: rate, duration: durationPerStep },
        { target: rate * 2, duration: '1s' },
        { target: rate * 2, duration: durationPerStep },
        { target: rate * 3, duration: '1s' },
        { target: rate * 3, duration: durationPerStep },
      ],
    };

export const options = {
  scenarios: { [profile]: scenario },
  thresholds: {
    workload_http_errors: ['rate==0'],
    checks: ['rate==1'],
    iterations: ['count>0'],
  },
};

export function setup() {
  const runId = Array.from(new Uint8Array(randomBytes(8)), (byte) =>
    byte.toString(16).padStart(2, '0')).join('');
  const credentials = JSON.stringify({
    username: `load-http-${runId}`,
    password: `load-${runId}`,
  });
  const registration = http.post(`${api}/auth/register`, credentials, requestOptions);
  if (registration.status !== 201) {
    fail(`Test user registration failed: HTTP ${registration.status}`);
  }
  const login = http.post(`${api}/auth/login`, credentials, requestOptions);
  if (login.status !== 200) {
    fail(`Test user login failed: HTTP ${login.status}`);
  }
  const minimumSession = (profile === 'steady' ? duration : duration * 3 + 2) + requestTimeoutSeconds;
  const session = login.json();
  if (!session.access_token || !(session.expires_in > minimumSession)) {
    fail(`The load profile and graceful stop require a session longer than ${minimumSession}s`);
  }
  return {
    symbol: `LOAD-${runId}`,
    userId: registration.json('id'),
    token: session.access_token,
  };
}

function record(response, operation, status) {
  const success = response.status === status;
  workloadRequests.add(1);
  workloadDuration.add(response.timings.duration);
  workloadErrors.add(!success);
  return check(response, { [`${operation} returns HTTP ${status}`]: () => success });
}

export default function ({ symbol, userId, token }) {
  if (Math.random() * 100 < bookPercent) {
    const book = http.get(`${api}/order_book/${symbol}`, {
      ...requestOptions,
      tags: { name: 'GET /api/order_book/{symbol}' },
    });
    record(book, 'read book', 200);
    return;
  }

  const authenticated = {
    ...requestOptions,
    headers: { ...requestOptions.headers, Authorization: `Bearer ${token}` },
  };
  const order = http.post(`${api}/orders`, JSON.stringify({
    user_id: userId,
    symbol,
    side: 'BUY',
    type: 'LIMIT',
    price: '100',
    quantity: '1',
  }), authenticated);
  if (!record(order, 'place order', 201)) {
    return;
  }

  const id = order.json('id');
  if (!check(id, { 'placement returns an order ID': (value) => Number.isInteger(value) && value > 0 })) {
    return;
  }
  try {
    const lookup = http.get(`${api}/orders/${id}`, {
      ...authenticated,
      tags: { name: 'GET /api/orders/{order_id}' },
    });
    record(lookup, 'read order', 200);
  } finally {
    const cancellation = http.post(`${api}/orders/${id}/cancel`, null, {
      ...authenticated,
      tags: { name: 'POST /api/orders/{order_id}/cancel' },
    });
    record(cancellation, 'cancel order', 200);
  }
}
