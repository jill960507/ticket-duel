//! Ticket stock and waiting room in Redis. Key names and the rules are in shared/buy.lua and shared/queue.lua.

use redis::aio::{ConnectionManager, ConnectionManagerConfig};
use redis::{AsyncCommands, Client, Script};
use sqlx::PgPool;

use crate::error::ApiError;

const BUY: &str = include_str!("../../shared/buy.lua");
const QUEUE: &str = include_str!("../../shared/queue.lua");
const RESTOCK: &str = include_str!("../../shared/restock.lua");

/// The results of shared/buy.lua.
pub enum Take {
    Ok,
    AlreadyBought,
    SoldOut,
    NotAdmitted,
    NoStockData,
}

/// What to do in shared/queue.lua. Only `Join` can add someone.
pub enum QueueAction {
    Join,
    Check,
}

/// The results of shared/queue.lua. The number is part of the only two results that have one.
pub enum Place {
    /// Holds the position in line; 1 = next.
    Waiting(i64),
    /// Holds the seconds left to buy.
    Admitted(i64),
    NotInQueue,
    AlreadyBought,
    SoldOut,
    NoQueue,
    NoStockData,
}

/// One Redis connection shared by all requests; it reconnects by itself, but never sends a failed command again.
/// That matters: if a reply got lost, buying again would answer "already_bought" to someone without an order.
#[derive(Clone)]
pub struct Stock {
    redis: ConnectionManager,
}

/// As many keys as names. `N` is known while compiling, so `let [a, b] = keys(id, ["a", "b"])` cannot go wrong.
fn keys<const N: usize>(event_id: i64, names: [&str; N]) -> [String; N] {
    names.map(|name| format!("event:{event_id}:{name}"))
}

impl Stock {
    pub async fn connect(url: &str) -> redis::RedisResult<Self> {
        // By default this library gives up on a reply after 0.5 seconds. Redis may have taken the ticket by then,
        // so wait for the answer, as the Django version does.
        let config = ConnectionManagerConfig::new().set_response_timeout(None);
        let redis = Client::open(url)?
            .get_connection_manager_with_config(config)
            .await?;
        Ok(Self { redis })
    }

    /// `None` when Redis has no stock data for this event.
    pub async fn remaining(&self, event_id: i64) -> redis::RedisResult<Option<i64>> {
        let [remaining_key] = keys(event_id, ["remaining"]);
        // Sending needs a `mut` connection. The clone is a second handle on the same connection, not a new one.
        self.redis.clone().get(remaining_key).await
    }

    pub async fn take(&self, event_id: i64, user_id: &str) -> Result<Take, ApiError> {
        let result: String = Script::new(BUY)
            .key(&keys(
                event_id,
                ["remaining", "buyers", "queue_rules", "admitted"],
            ))
            .arg(user_id)
            .invoke_async(&mut self.redis.clone())
            .await?;
        match result.as_str() {
            "ok" => Ok(Take::Ok),
            "already_bought" => Ok(Take::AlreadyBought),
            "sold_out" => Ok(Take::SoldOut),
            "not_admitted" => Ok(Take::NotAdmitted),
            "no_stock_data" => Ok(Take::NoStockData),
            other => Err(ApiError::Internal(format!("buy.lua returned {other:?}"))),
        }
    }

    pub async fn queue(
        &self,
        event_id: i64,
        user_id: &str,
        action: QueueAction,
    ) -> Result<Place, ApiError> {
        let (result, number): (String, i64) = Script::new(QUEUE)
            .key(&keys(
                event_id,
                ["remaining", "buyers", "queue_rules", "waiting", "admitted"],
            ))
            .arg(user_id)
            .arg(match action {
                QueueAction::Join => "join",
                QueueAction::Check => "check",
            })
            .invoke_async(&mut self.redis.clone())
            .await?;
        match result.as_str() {
            "waiting" => Ok(Place::Waiting(number)),
            "admitted" => Ok(Place::Admitted(number)),
            "not_in_queue" => Ok(Place::NotInQueue),
            "already_bought" => Ok(Place::AlreadyBought),
            "sold_out" => Ok(Place::SoldOut),
            "no_queue" => Ok(Place::NoQueue),
            "no_stock_data" => Ok(Place::NoStockData),
            other => Err(ApiError::Internal(format!("queue.lua returned {other:?}"))),
        }
    }

    /// Puts one ticket back. With `forget_buyer`, that person can buy again.
    pub async fn put_back(
        &self,
        event_id: i64,
        forget_buyer: Option<&str>,
    ) -> redis::RedisResult<()> {
        // `None` sends no argument at all, which is how restock.lua knows to keep the buyer.
        Script::new(RESTOCK)
            .key(&keys(event_id, ["remaining", "buyers"]))
            .arg(forget_buyer)
            .invoke_async(&mut self.redis.clone())
            .await
    }

    /// Overwrites Redis with what the database says, and empties the waiting rooms. Only safe while nobody is buying.
    pub async fn rebuild(&self, db: &PgPool) -> Result<(), ApiError> {
        // A column that can be NULL has to be read as an `Option`.
        let events: Vec<(i64, i32, Option<i32>, Option<i32>)> =
            sqlx::query_as("SELECT id, total, queue_slots, queue_seconds FROM events")
                .fetch_all(db)
                .await?;
        for (event_id, total, queue_slots, queue_seconds) in events {
            let buyers: Vec<String> =
                sqlx::query_scalar("SELECT user_id FROM orders WHERE event_id = $1")
                    .bind(event_id)
                    .fetch_all(db)
                    .await?;
            let [
                remaining_key,
                buyers_key,
                rules_key,
                waiting_key,
                admitted_key,
            ] = keys(
                event_id,
                ["remaining", "buyers", "queue_rules", "waiting", "admitted"],
            );
            let mut pipe = redis::pipe();
            pipe.atomic()
                .set(remaining_key, i64::from(total) - buyers.len() as i64)
                .del(&[&buyers_key, &rules_key, &waiting_key, &admitted_key]);
            if !buyers.is_empty() {
                pipe.sadd(&buyers_key, buyers);
            }
            if let (Some(slots), Some(seconds)) = (queue_slots, queue_seconds) {
                pipe.hset_multiple(&rules_key, &[("slots", slots), ("seconds", seconds)]);
            }
            pipe.exec_async(&mut self.redis.clone()).await?;
        }
        Ok(())
    }
}
