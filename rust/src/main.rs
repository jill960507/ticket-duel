//! Starts the server. Settings come from the environment: PORT, DATABASE_URL, REDIS_URL, TEST_MODE
//! (docs/AGENT_PLAYBOOK.md, section 5).
//!
//! Compared with the Django version: one process with many async tasks, instead of several worker processes with
//! threads. So "only once, before taking requests" is simply a line before `axum::serve`.

mod api;
mod error;
mod stock;

use std::{env, thread};

use sqlx::PgPool;
use sqlx::postgres::PgPoolOptions;
use tokio::net::TcpListener;

use crate::stock::Stock;

// Read while compiling, so the finished program does not need these files next to it.
const SCHEMA: &str = include_str!("../../shared/schema.sql");

/// What every request needs. Each request gets a clone, which is cheap: both fields only point to shared connections.
#[derive(Clone)]
pub struct App {
    pub db: PgPool,
    pub stock: Stock,
}

/// `?` after a call means: on an error, return it from this function at once. Returning an error from `main` prints it
/// and ends the program, so when any step below fails the server does not start.
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    // Take the port first: when an older server is still selling, this one stops here and leaves Redis alone.
    let port = env::var("PORT").unwrap_or_else(|_| "8000".to_owned());
    let listener = TcpListener::bind(format!("0.0.0.0:{port}")).await?;

    // As many as the Django version can open: 4 threads in each worker, one worker per core.
    let connections = 4 * thread::available_parallelism()?.get() as u32;
    let db = PgPoolOptions::new()
        .max_connections(connections)
        .connect(&env::var("DATABASE_URL")?)
        .await?;
    let stock = Stock::connect(&env::var("REDIS_URL")?).await?;

    sqlx::raw_sql(SCHEMA).execute(&db).await?;
    stock.rebuild(&db).await?;

    let test_mode = env::var("TEST_MODE").is_ok_and(|value| value == "1");
    println!("Listening on port {port}");
    axum::serve(listener, api::router(App { db, stock }, test_mode)).await?;
    Ok(())
}
