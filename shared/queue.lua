-- Joins the waiting room, or looks up one's place in it. Shared by both backends (docs/spec.md, 排隊室).
-- Redis keys are described in buy.lua.
--
-- KEYS = remaining, buyers, queue_rules, waiting, admitted (in this order)
-- ARGV[1] = user_id   ARGV[2] = "join" or "check" ("check" never adds anyone)
--
-- Returns two values, a result and a number (0 where none is given below):
--   "waiting", position       still in line; 1 = next
--   "admitted", seconds       may buy now, for this many seconds (rounded up)
--   "not_in_queue"            only for "check": never joined, or the turn has ended
--   "already_bought"          this person has a ticket (also when sold out)
--   "sold_out"                no tickets left
--   "no_queue"                this event has no waiting room; the caller answers 404
--   "no_stock_data"           the remaining key is missing; the caller answers as for buy.lua
--
-- Nothing runs on a timer: every call first ends the turns that are over and gives the free slots to the next in line.

local remaining = redis.call('GET', KEYS[1])
if not remaining then
  return {'no_stock_data', 0}
end
local rules = redis.call('HMGET', KEYS[3], 'slots', 'seconds')
if not rules[1] then
  return {'no_queue', 0}
end
if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then
  return {'already_bought', 0}
end
if tonumber(remaining) <= 0 then
  return {'sold_out', 0}
end

local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[5], '-inf', now)

if ARGV[2] == 'join' and not redis.call('ZSCORE', KEYS[5], ARGV[1]) and not redis.call('ZSCORE', KEYS[4], ARGV[1]) then
  local last = redis.call('ZRANGE', KEYS[4], -1, -1, 'WITHSCORES')
  redis.call('ZADD', KEYS[4], (last[2] or 0) + 1, ARGV[1])
end

local free = rules[1] - redis.call('ZCARD', KEYS[5])
if free > 0 then
  local next_in_line = redis.call('ZPOPMIN', KEYS[4], free) -- user_id, score, user_id, score, ...
  for i = 1, #next_in_line, 2 do
    redis.call('ZADD', KEYS[5], now + rules[2] * 1000, next_in_line[i])
  end
end

local turn_ends = redis.call('ZSCORE', KEYS[5], ARGV[1])
if turn_ends then
  return {'admitted', math.ceil((turn_ends - now) / 1000)}
end
local ahead = redis.call('ZRANK', KEYS[4], ARGV[1])
if ahead then
  return {'waiting', ahead + 1}
end
return {'not_in_queue', 0}
