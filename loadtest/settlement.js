import { check } from 'k6';
import { randomBytes } from 'k6/crypto';
import exec from 'k6/execution';
import http from 'k6/http';
import { Trend } from 'k6/metrics';
import ws from 'k6/ws';

const api = 'http://app:8000/api';
const origin = __ENV.LOAD_WS_ORIGIN ?? 'http://localhost:8000';
const iterations = Number(__ENV.LOAD_SETTLEMENT_ITERATIONS ?? 1);
const eventTimeout = 10000;
const maxDurationSeconds = 300;
const settlementLatency = new Trend('trade_settlement_duration', true);
const requestOptions = {
  headers: { 'Content-Type': 'application/json' },
  redirects: 0,
  timeout: '5s',
};

if (!Number.isSafeInteger(iterations) || iterations < 1) {
  throw new Error('LOAD_SETTLEMENT_ITERATIONS must be a positive integer');
}

export const options = {
  scenarios: {
    settlement: {
      executor: 'shared-iterations',
      vus: 1,
      iterations,
      maxDuration: `${maxDurationSeconds}s`,
      gracefulStop: '0s',
    },
  },
  thresholds: {
    checks: ['rate==1'],
    iterations: [`count==${iterations}`],
  },
};

function expect(step, condition, detail = '') {
  if (!check(condition, { [step]: (passed) => passed })) {
    exec.test.abort(detail ? `${step}: ${detail}` : step);
  }
}

function registerTrader(runId, role) {
  const credentials = JSON.stringify({
    username: `load-${role}-${runId}`,
    password: `settlement-${runId}`,
  });
  const registration = http.post(`${api}/auth/register`, credentials, requestOptions);
  expect(`register ${role}`, registration.status === 201, `HTTP ${registration.status}`);
  const login = http.post(`${api}/auth/login`, credentials, requestOptions);
  expect(`log in ${role}`, login.status === 200, `HTTP ${login.status}`);
  const userId = registration.json('id');
  const session = login.json();
  expect(`${role} has a valid session`, Number.isInteger(userId) && userId > 0 &&
    typeof session.access_token === 'string' && session.access_token.length > 0 &&
    session.expires_in > maxDurationSeconds);
  return { userId, token: session.access_token };
}

export function setup() {
  const runId = Array.from(new Uint8Array(randomBytes(8)), (byte) =>
    byte.toString(16).padStart(2, '0')).join('');
  return {
    symbol: `SETTLE-${runId}`,
    maker: registerTrader(runId, 'maker'),
    taker: registerTrader(runId, 'taker'),
  };
}

function placeOrder(trader, symbol, side) {
  return http.post(`${api}/orders`, JSON.stringify({
    user_id: trader.userId,
    symbol,
    side,
    type: 'LIMIT',
    price: '100',
    quantity: '1',
  }), {
    ...requestOptions,
    headers: { ...requestOptions.headers, Authorization: `Bearer ${trader.token}` },
  });
}

export default function ({ symbol, maker, taker }) {
  let makerId;
  let takerId;
  let submittedAt;
  let settled = false;
  const handshake = ws.connect('ws://app:8000/ws', {
    headers: { Origin: origin, Cookie: `access_token=${taker.token}` },
  }, (socket) => {
    socket.on('message', (raw) => {
      const receivedAt = Date.now();
      const { type, payload } = JSON.parse(raw);
      if (type !== 'trade.settled' || payload.symbol !== symbol ||
          payload.maker_order_id !== makerId || payload.taker_order_id !== takerId) {
        return;
      }
      settlementLatency.add(receivedAt - submittedAt);
      settled = true;
      socket.close();
    });

    socket.on('open', () => {
      const resting = placeOrder(maker, symbol, 'SELL');
      expect('maker order accepted', resting.status === 201, `HTTP ${resting.status}`);
      makerId = resting.json('id');
      expect('maker order rests in the book', Number.isInteger(makerId) && resting.json('status') === 'OPEN');

      submittedAt = Date.now();
      const crossing = placeOrder(taker, symbol, 'BUY');
      expect('taker order accepted', crossing.status === 201, `HTTP ${crossing.status}`);
      takerId = crossing.json('id');
      expect('taker order filled', Number.isInteger(takerId) && crossing.json('status') === 'FILLED');
      socket.setTimeout(() => socket.close(), Math.max(1, eventTimeout - (Date.now() - submittedAt)));
    });
  });
  expect('WebSocket connected', handshake.status === 101, `HTTP ${handshake.status}`);
  expect('received trade.settled for both orders', settled, `maker order ${makerId}, taker order ${takerId}`);
}
