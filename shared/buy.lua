-- Takes one ticket for one person. Shared by both backends (docs/spec.md, 防超賣做法).
--
-- Redis keys ({id} is the event id, for example event:1:remaining):
--   event:{id}:remaining  string  tickets left
--   event:{id}:buyers     set     user_id of everyone who has a ticket
--
-- KEYS[1] = event:{id}:remaining   KEYS[2] = event:{id}:buyers   ARGV[1] = user_id
--
-- Returns one of:
--   "ok"              one ticket taken, buyer recorded; the caller now inserts the order
--   "already_bought"  this person has a ticket (also when sold out)
--   "sold_out"        no tickets left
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
redis.call('DECR', KEYS[1])
redis.call('SADD', KEYS[2], ARGV[1])
return 'ok'
