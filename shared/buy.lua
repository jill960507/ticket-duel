-- Takes one ticket for one person. Shared by both backends (docs/spec.md, 防超賣做法).
--
-- Redis keys ({id} is the event id, for example event:1:remaining):
--   event:{id}:remaining    string      tickets left
--   event:{id}:buyers       set         user_id of everyone who has a ticket
--   event:{id}:queue_rules  hash        slots, seconds (events.queue_slots and queue_seconds); missing = no waiting room
--   event:{id}:waiting      sorted set  user_id of everyone in line; the lowest score is next
--   event:{id}:admitted     sorted set  user_id of everyone whose turn it is; score = when that ends (Redis clock, ms)
--
-- KEYS = remaining, buyers, queue_rules, admitted (in this order)   ARGV[1] = user_id
--
-- Returns one of:
--   "ok"              one ticket taken, buyer recorded; the caller now inserts the order
--   "already_bought"  this person has a ticket (also when sold out)
--   "sold_out"        no tickets left
--   "not_admitted"    this event has a waiting room and it is not (or no longer) this person's turn
--   "no_stock_data"   the remaining key is missing; the caller answers 500 and must not refill it
--
-- Redis runs a script without interleaving other commands, so no two buyers can take the same last ticket.

local remaining = redis.call('GET', KEYS[1])
if not remaining then
  return 'no_stock_data'
end
if redis.call('SISMEMBER', KEYS[2], ARGV[1]) == 1 then
  return 'already_bought'
end
if tonumber(remaining) <= 0 then
  return 'sold_out'
end
if redis.call('EXISTS', KEYS[3]) == 1 then
  local time = redis.call('TIME')
  local now = time[1] * 1000 + math.floor(time[2] / 1000)
  local turn_ends = redis.call('ZSCORE', KEYS[4], ARGV[1])
  if not turn_ends or tonumber(turn_ends) <= now then
    return 'not_admitted'
  end
  redis.call('ZREM', KEYS[4], ARGV[1]) -- Frees the slot; queue.lua gives it to the next in line.
end
redis.call('DECR', KEYS[1])
redis.call('SADD', KEYS[2], ARGV[1])
return 'ok'
