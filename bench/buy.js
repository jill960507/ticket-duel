// One round: 10,000 requests from 10,000 different people for 100 tickets (docs/spec.md, 成功標準).
// Started by bench/run.py, which sets BASE_URL and SUMMARY (the file to write) and checks the numbers.
import exec from 'k6/execution';
import http from 'k6/http';
import { Counter } from 'k6/metrics';

const results = { ok: new Counter('ok'), sold_out: new Counter('sold_out'), other: new Counter('other') };

export const options = {
  scenarios: {
    // 100 connections. Each sends its next request as soon as it has the answer to the last one.
    rush: { executor: 'shared-iterations', vus: 100, iterations: 10000, maxDuration: '5m' },
  },
  summaryTrendStats: ['med', 'p(99)'],
};

function resultOf(response) {
  if (response.status === 201) return 'ok';
  if (response.status === 409 && response.json('error') === 'sold_out') return 'sold_out';
  return 'other';
}

export default function () {
  const body = JSON.stringify({ user_id: `user-${exec.scenario.iterationInTest}` });
  const response = http.post(`${__ENV.BASE_URL}/events/1/buy`, body, { headers: { 'Content-Type': 'application/json' } });
  results[resultOf(response)].add(1);
}

export function handleSummary({ metrics }) {
  // A counter that was never added to is missing from the metrics.
  const count = name => metrics[name]?.values.count ?? 0;
  return {
    [__ENV.SUMMARY]: JSON.stringify({
      requests_per_second: metrics.http_reqs.values.rate,
      p50_ms: metrics.http_req_duration.values.med,
      p99_ms: metrics.http_req_duration.values['p(99)'],
      ok: count('ok'),
      sold_out: count('sold_out'),
      other: count('other'),
    }),
  };
}
