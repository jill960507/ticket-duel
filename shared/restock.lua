-- Puts one ticket back after buy.lua took it but the order was not written. Shared by both backends
-- (docs/spec.md, 防超賣做法, points 3, 4 and 7). Redis keys are described in buy.lua.
--
-- KEYS[1] = event:{id}:remaining   KEYS[2] = event:{id}:buyers
-- ARGV[1] = user_id to forget, so that this person can buy again. Leave it out to keep the buyer recorded.
--
-- Returns 1 when the ticket was put back, 0 when the stock data is gone (then nothing is changed).

if redis.call('EXISTS', KEYS[1]) == 0 then
  return 0
end
redis.call('INCR', KEYS[1])
if ARGV[1] then
  redis.call('SREM', KEYS[2], ARGV[1])
end
return 1
