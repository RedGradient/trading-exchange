import { check } from 'k6';
import exec from 'k6/execution';
import http from 'k6/http';
import { Trend } from 'k6/metrics';
import ws from 'k6/ws';

import runHttp, { options as httpOptions, setup as setupHttp } from './http.js';

const connections = Number(__ENV.LOAD_WS_CONNECTIONS ?? 5);
const duration = Number(__ENV.LOAD_DURATION ?? 60);
const origin = __ENV.LOAD_WS_ORIGIN ?? 'http://localhost:8000';
const commandLatency = new Trend('ws_order_placement_duration', true);

if (!Number.isSafeInteger(connections) || connections < 1) {
  throw new Error('LOAD_WS_CONNECTIONS must be a positive integer');
}
if (duration < 3) {
  throw new Error('LOAD_DURATION must be at least 3 seconds for the WebSocket scenario');
}

export const options = {
  scenarios: {
    steady: { ...httpOptions.scenarios.steady, exec: 'runHttp' },
    websocket: {
      executor: 'per-vu-iterations',
      vus: connections,
      iterations: 1,
      maxDuration: `${duration + 15}s`,
      gracefulStop: '0s',
      exec: 'runWebSocket',
    },
  },
  thresholds: {
    ...httpOptions.thresholds,
    'iterations{scenario:steady}': ['count>0'],
    'iterations{scenario:websocket}': [`count==${connections}`],
  },
};

export { runHttp };
export const setup = setupHttp;

export function runWebSocket({ symbol, token }) {
  const connectionId = exec.vu.idInTest;
  const orderSymbol = `WS-${symbol.slice(5)}-${connectionId}`;
  const requestId = `order-${connectionId}`;
  let sentAt;
  let orderId;
  let placed = false;
  let receivedSnapshot = false;
  let heldForDuration = false;

  const handshake = ws.connect('ws://app:8000/ws', {
    headers: { Origin: origin, Cookie: `access_token=${token}` },
  }, (socket) => {
    socket.on('message', (raw) => {
      const { type, id, payload } = JSON.parse(raw);
      if (type === 'order.placed' && id === requestId && payload.symbol === orderSymbol) {
        orderId = payload.id;
        placed = Number.isInteger(orderId) && orderId > 0 && payload.status === 'OPEN';
        if (placed) {
          commandLatency.add(Date.now() - sentAt);
        }
      }
      if (type === 'order_book.snapshot' && payload.symbol === orderSymbol &&
          payload.bids.some(([price, quantity]) => Number(price) === 100 && Number(quantity) === 1)) {
        receivedSnapshot = true;
      }
    });

    socket.on('open', () => {
      socket.setTimeout(() => {
        sentAt = Date.now();
        socket.send(JSON.stringify({
          type: 'order.place',
          id: requestId,
          payload: { symbol: orderSymbol, side: 'BUY', type: 'LIMIT', price: '100', quantity: '1' },
        }));
      }, 1000);
      socket.setTimeout(() => {
        heldForDuration = true;
        socket.close();
      }, duration * 1000);
    });
  });

  check(handshake, { 'WebSocket handshake returns HTTP 101': (response) => response.status === 101 });
  check(heldForDuration, { 'WebSocket stayed open for the configured duration': (value) => value });
  check(placed, { 'received order.placed for this command': (value) => value });
  check(receivedSnapshot, { 'received the book snapshot with the test order': (value) => value });

  if (placed) {
    const cancellation = http.post(`http://app:8000/api/orders/${orderId}/cancel`, null, {
      headers: { Authorization: `Bearer ${token}` },
      tags: { name: 'POST /api/orders/{order_id}/cancel' },
      redirects: 0,
      timeout: '5s',
    });
    check(cancellation, { 'WebSocket test order was cancelled': (response) => response.status === 200 });
  }
}
