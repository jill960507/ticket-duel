// Runs shared/buy.lua on a real Redis and shared/schema.sql on a real Postgres.
// Needs REDIS_URL and DATABASE_URL (CI sets both); without them these tests are reported as skipped.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { randomInt } from 'node:crypto';
import { once } from 'node:events';
import { readFileSync } from 'node:fs';
import { connect } from 'node:net';

const { REDIS_URL, DATABASE_URL } = process.env;
const needsRedis = { skip: REDIS_URL ? false : 'REDIS_URL is not set', timeout: 20_000 };
const needsPostgres = { skip: DATABASE_URL ? false : 'DATABASE_URL is not set', timeout: 20_000 };
const BUY = readFileSync('shared/buy.lua', 'utf8');

// Just enough of the Redis protocol for the single-line and bulk-string replies used here; one command at a time.
async function redis() {
  const url = new URL(REDIS_URL);
  const socket = connect(Number(url.port || 6379), url.hostname);
  await once(socket, 'connect');
  const send = async (...args) => {
    socket.write(`*${args.length}\r\n` + args.map(arg => `$${Buffer.byteLength(String(arg))}\r\n${arg}\r\n`).join(''));
    let reply = '';
    const complete = () => reply.endsWith('\r\n') && (reply[0] !== '$' || reply.startsWith('$-1') || reply.split('\r\n').length > 2);
    while (!complete()) reply += (await once(socket, 'data'))[0];
    if (reply[0] === '-') throw new Error(reply.trim());
    if (reply[0] === '$') return reply.startsWith('$-1') ? null : reply.split('\r\n')[1];
    return reply[0] === ':' ? Number(reply.slice(1)) : reply.slice(1).trim();
  };
  return { send, close: () => socket.destroy() };
}

// A random event id keeps the test away from event 1, which a running server may be using.
async function withEvent(run) {
  const client = await redis();
  const id = randomInt(1_000_000, 2 ** 40);
  const keys = [`event:${id}:remaining`, `event:${id}:buyers`];
  try {
    await run({
      send: client.send, keys,
      buy: (user, send = client.send) => send('EVAL', BUY, 2, ...keys, user),
    });
  } finally {
    await client.send('DEL', ...keys).catch(() => {});
    client.close();
  }
}

test('buy.lua gives each of the four results and changes data only on ok', needsRedis, () => withEvent(async ({ send, keys, buy }) => {
  const [remaining, buyers] = keys;
  assert.equal(await buy('a'), 'no_stock_data');
  assert.equal(await send('EXISTS', ...keys), 0, 'missing stock data is not refilled');

  await send('SET', remaining, 2);
  assert.equal(await buy('a'), 'ok');
  assert.equal(await buy('a'), 'already_bought');
  assert.equal(await send('GET', remaining), '1');

  assert.equal(await buy('b'), 'ok');
  assert.equal(await buy('c'), 'sold_out');
  assert.equal(await buy('a'), 'already_bought', 'a buyer is told already_bought even when sold out');
  assert.equal(await send('GET', remaining), '0');
  assert.equal(await send('SCARD', buyers), 2);

  await send('DEL', remaining);
  assert.equal(await buy('a'), 'no_stock_data', 'missing stock data is checked before the buyers');
}));

test('buy.lua never oversells when many connections buy at once', needsRedis, () => withEvent(async ({ send, keys, buy }) => {
  await send('SET', keys[0], 100);
  const clients = await Promise.all(Array.from({ length: 30 }, redis));
  try {
    // 300 people, each trying twice through different connections.
    const results = (await Promise.all(clients.map(async (client, c) => {
      const own = [];
      for (let i = 0; i < 20; i++) own.push(await buy(`user-${(c * 10 + i) % 300}`, client.send));
      return own;
    }))).flat();
    assert.equal(results.filter(result => result === 'ok').length, 100);
    assert.ok(results.every(result => ['ok', 'sold_out', 'already_bought'].includes(result)));
    assert.equal(await send('GET', keys[0]), '0');
    assert.equal(await send('SCARD', keys[1]), 100);
  } finally {
    clients.forEach(client => client.close());
  }
}));

test('schema.sql can run twice, keeps data, and allows one order per person', needsPostgres, () => {
  // Everything happens in a schema of its own, so the tables of a running server are not touched.
  const schema = `test_${randomInt(2 ** 40)}`;
  const psql = (args, options = `-c search_path=${schema}`) => execFileSync('psql', [DATABASE_URL, '-XqAt', '-v', 'ON_ERROR_STOP=1', ...args],
    { encoding: 'utf8', stdio: 'pipe', env: { ...process.env, PGOPTIONS: `${options} -c client_min_messages=warning` } }).trim();
  const order = "INSERT INTO orders (event_id, user_id) VALUES (1, 'a')";
  psql(['-c', `CREATE SCHEMA ${schema}`], '');
  try {
    psql(['-f', 'shared/schema.sql']);
    psql(['-c', order]);
    psql(['-f', 'shared/schema.sql']);
    assert.equal(psql(['-c', 'SELECT id, total FROM events']), '1|100');
    assert.equal(psql(['-c', 'SELECT event_id, user_id, created_at IS NOT NULL FROM orders']), '1|a|t');
    assert.throws(() => psql(['-c', order]), /orders_event_user_key/);
  } finally {
    psql(['-c', `DROP SCHEMA ${schema} CASCADE`], '');
  }
});
