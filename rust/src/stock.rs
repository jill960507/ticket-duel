//! Ticket stock in Redis. Key names and the buying rules are in shared/buy.lua.

use redis::aio::{ConnectionManager, ConnectionManagerConfig};
use redis::{AsyncCommands, Client, Script};
use sqlx::PgPool;

use crate::error::ApiError;

const BUY: &str = include_str!("../../shared/buy.lua");
const RESTOCK: &str = include_str!("../../shared/restock.lua");

/// The four results of shared/buy.lua.
pub enum Take {
    Ok,
    AlreadyBought,
    SoldOut,
    NoStockData,
}

/// One Redis connection shared by all requests; it reconnects by itself, but never sends a failed command again.
/// That matters: if a reply got lost, buying again would answer "already_bought" to someone without an order.
#[derive(Clone)]
pub struct Stock {
    redis: ConnectionManager,
}

fn keys(event_id: i64) -> [String; 2] {
    [
        format!("event:{event_id}:remaining"),
        format!("event:{event_id}:buyers"),
    ]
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
        let [remaining_key, _] = keys(event_id);
        // Sending needs a `mut` connection. The clone is a second handle on the same connection, not a new one.
        self.redis.clone().get(remaining_key).await
    }

    pub async fn take(&self, event_id: i64, user_id: &str) -> Result<Take, ApiError> {
        let result: String = Script::new(BUY)
            .key(&keys(event_id))
            .arg(user_id)
            .invoke_async(&mut self.redis.clone())
            .await?;
        match result.as_str() {
            "ok" => Ok(Take::Ok),
            "already_bought" => Ok(Take::AlreadyBought),
            "sold_out" => Ok(Take::SoldOut),
            "no_stock_data" => Ok(Take::NoStockData),
            other => Err(ApiError::Internal(format!("buy.lua returned {other:?}"))),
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
            .key(&keys(event_id))
            .arg(forget_buyer)
            .invoke_async(&mut self.redis.clone())
            .await
    }

    /// Overwrites Redis with what the database says. Only safe while nobody is buying.
    pub async fn rebuild(&self, db: &PgPool) -> Result<(), ApiError> {
        let events: Vec<(i64, i32)> = sqlx::query_as("SELECT id, total FROM events")
            .fetch_all(db)
            .await?;
        for (event_id, total) in events {
            let buyers: Vec<String> =
                sqlx::query_scalar("SELECT user_id FROM orders WHERE event_id = $1")
                    .bind(event_id)
                    .fetch_all(db)
                    .await?;
            let [remaining_key, buyers_key] = keys(event_id);
            let mut pipe = redis::pipe();
            pipe.atomic()
                .set(remaining_key, i64::from(total) - buyers.len() as i64)
                .del(&buyers_key);
            if !buyers.is_empty() {
                pipe.sadd(&buyers_key, buyers);
            }
            pipe.exec_async(&mut self.redis.clone()).await?;
        }
        Ok(())
    }
}
