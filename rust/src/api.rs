//! The API in docs/spec.md.
//!
//! The arguments of a handler say what it needs from the request ("extractors" in axum). They are filled in from left
//! to right, and when one of them fails, the handler does not run and the client gets that extractor's error.

use axum::body::Bytes;
use axum::extract::rejection::{BytesRejection, PathRejection};
use axum::extract::{DefaultBodyLimit, FromRequestParts, Path, State};
use axum::http::StatusCode;
use axum::http::request::Parts;
use axum::routing::{get, post};
use axum::{Json, Router};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::App;
use crate::error::ApiError;
use crate::stock::{Place, QueueAction, Take};

const MAX_USER_ID_LENGTH: usize = 64;
const MAX_BODY_BYTES: usize = 2_621_440; // Django's default. A longer body is a bad_request in both versions.

pub fn router(app: App, test_mode: bool) -> Router {
    // For any method that is not the right one. axum lets HEAD through to a GET handler unless `.head` says otherwise.
    // Taking an EventId makes /events/abc a 404 with every method.
    let get_only = || async { ApiError::MethodNotAllowed("GET") };
    let post_only = || async { ApiError::MethodNotAllowed("POST") };
    let event_get_only = |_: EventId| async { ApiError::MethodNotAllowed("GET") };
    let event_post_only = |_: EventId| async { ApiError::MethodNotAllowed("POST") };

    let mut router = Router::new()
        .route(
            "/events/{event_id}",
            get(event).head(event_get_only).fallback(event_get_only),
        )
        .route(
            "/events/{event_id}/buy",
            post(buy).fallback(event_post_only),
        )
        .route(
            "/events/{event_id}/queue",
            post(join_queue).fallback(event_post_only),
        )
        // The star also takes slashes: a user_id may contain them.
        .route(
            "/events/{event_id}/queue/{*user_id}",
            get(queue_place)
                .head(event_get_only)
                .fallback(event_get_only),
        )
        .route(
            "/users/{user_id}/orders",
            get(user_orders).head(get_only).fallback(get_only),
        );
    if test_mode {
        router = router.route("/test/reset", post(reset).fallback(post_only));
    }
    router
        .fallback(|| async { ApiError::NotFound })
        .layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .with_state(app)
}

/// The {event_id} in the path. `None` is a number too large for a bigint, so no event can have it.
struct EventId(Option<i64>);

impl EventId {
    fn parse(text: &str) -> Result<Self, ApiError> {
        // Digits only: Rust's own parsing also accepts "+1" and "-1", which Django does not take for an event.
        if text.is_empty() || !text.bytes().all(|byte| byte.is_ascii_digit()) {
            return Err(ApiError::NotFound);
        }
        Ok(Self(text.parse().ok()))
    }
}

/// Makes `EventId` usable as a handler argument, like a path converter in Django.
impl<S: Send + Sync> FromRequestParts<S> for EventId {
    type Rejection = ApiError;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, ApiError> {
        // Picked by name, because some paths have a {user_id} too.
        #[derive(Deserialize)]
        struct Params {
            event_id: String,
        }
        match Path::<Params>::from_request_parts(parts, state).await {
            Ok(Path(params)) => Self::parse(&params.event_id),
            Err(_) => Err(ApiError::NotFound), // For example %FF, which is not text.
        }
    }
}

async fn event(
    State(app): State<App>,
    EventId(event_id): EventId,
) -> Result<Json<Value>, ApiError> {
    let event_id = event_id.ok_or(ApiError::NotFound)?;
    // SQLx sends the SQL as written; there is no ORM. The type on the left says how to read the columns.
    let found: Option<(String, i32)> =
        sqlx::query_as("SELECT name, total FROM events WHERE id = $1")
            .bind(event_id)
            .fetch_optional(&app.db)
            .await?;
    let (name, total) = found.ok_or(ApiError::NotFound)?;
    let remaining = app
        .stock
        .remaining(event_id)
        .await?
        .ok_or_else(|| no_stock_data(event_id))?;
    Ok(Json(
        json!({ "id": event_id, "name": name, "total": total, "remaining": remaining }),
    ))
}

/// Redis has no stock for an event that exists. Sales stop until the server is restarted.
fn no_stock_data(event_id: i64) -> ApiError {
    ApiError::Internal(format!("no stock data for event {event_id}"))
}

/// Redis knows nothing about this event: either it does not exist, or its stock got lost.
async fn unknown_event(app: &App, event_id: i64) -> Result<ApiError, ApiError> {
    let exists: bool = sqlx::query_scalar("SELECT EXISTS (SELECT 1 FROM events WHERE id = $1)")
        .bind(event_id)
        .fetch_one(&app.db)
        .await?;
    Ok(if exists {
        no_stock_data(event_id)
    } else {
        ApiError::NotFound
    })
}

/// The user_id in the body, or `None` when the request is not valid. Here `?` returns `None` early.
fn read_user_id(body: &[u8]) -> Option<String> {
    // Not `#[derive(Deserialize)] struct Body { user_id: String }`: serde would also fill that from a list, ["u1"].
    let Value::Object(mut body) = serde_json::from_slice(body).ok()? else {
        return None;
    };
    // Half of a surrogate pair ("\ud800") was already refused above: a Rust String is always valid Unicode.
    let Value::String(user_id) = body.remove("user_id")? else {
        return None;
    };
    // Characters, not bytes: `user_id.len()` would count one Chinese character as 3.
    let length_ok = (1..=MAX_USER_ID_LENGTH).contains(&user_id.chars().count());
    // PostgreSQL cannot store NUL.
    (length_ok && !user_id.contains('\0')).then_some(user_id)
}

fn user_id_from(body: Result<Bytes, BytesRejection>) -> Result<String, ApiError> {
    body.ok()
        .and_then(|body| read_user_id(&body))
        .ok_or(ApiError::BadRequest)
}

/// Reads the body as bytes, not with axum's `Json`: that one insists on a Content-Type header and has its own errors.
async fn buy(
    State(app): State<App>,
    EventId(event_id): EventId,
    body: Result<Bytes, BytesRejection>,
) -> Result<(StatusCode, Json<Value>), ApiError> {
    let user_id = user_id_from(body)?;
    let event_id = event_id.ok_or(ApiError::NotFound)?;

    // When a client hangs up, axum drops the handler: it stops for good at the `.await` it was waiting on. That could be
    // after the ticket was taken and before the order was written. A spawned task is separate and always runs to its end.
    let order_id = tokio::spawn(sell_ticket(app, event_id, user_id))
        .await
        .map_err(|error| ApiError::Internal(format!("buying stopped: {error}")))??;
    Ok((StatusCode::CREATED, Json(json!({ "order_id": order_id }))))
}

/// Takes a ticket in Redis, then writes the order. Returns the order id.
async fn sell_ticket(app: App, event_id: i64, user_id: String) -> Result<i64, ApiError> {
    match app.stock.take(event_id, &user_id).await? {
        Take::Ok => {}
        Take::AlreadyBought => return Err(ApiError::AlreadyBought),
        Take::SoldOut => return Err(ApiError::SoldOut),
        Take::NotAdmitted => return Err(ApiError::NotAdmitted),
        Take::NoStockData => return Err(unknown_event(&app, event_id).await?),
    }

    let written =
        sqlx::query_scalar("INSERT INTO orders (event_id, user_id) VALUES ($1, $2) RETURNING id")
            .bind(event_id)
            .bind(&user_id)
            .fetch_one(&app.db)
            .await;
    match written {
        Ok(order_id) => Ok(order_id),
        // This person does have a ticket, Redis just did not know: keep them recorded as a buyer.
        Err(sqlx::Error::Database(error)) if error.is_unique_violation() => {
            app.stock.put_back(event_id, None).await?;
            Err(ApiError::AlreadyBought)
        }
        Err(error) => {
            // Printed here too: if putting the ticket back also fails, that second error is the one returned.
            eprintln!("order not written: {error}");
            app.stock.put_back(event_id, Some(&user_id)).await?;
            Err(error.into())
        }
    }
}

/// Not in a spawned task like `buy`: the script is the only step, so a client that hangs up leaves nothing half done.
async fn join_queue(
    State(app): State<App>,
    EventId(event_id): EventId,
    body: Result<Bytes, BytesRejection>,
) -> Result<Json<Value>, ApiError> {
    let user_id = user_id_from(body)?;
    queue(&app, event_id, &user_id, QueueAction::Join).await
}

async fn queue_place(
    State(app): State<App>,
    EventId(event_id): EventId,
    Path((_, user_id)): Path<(String, String)>,
) -> Result<Json<Value>, ApiError> {
    queue(&app, event_id, &user_id, QueueAction::Check).await
}

async fn queue(
    app: &App,
    event_id: Option<i64>,
    user_id: &str,
    action: QueueAction,
) -> Result<Json<Value>, ApiError> {
    let event_id = event_id.ok_or(ApiError::NotFound)?;
    match app.stock.queue(event_id, user_id, action).await? {
        Place::Waiting(position) => Ok(Json(json!({ "status": "waiting", "position": position }))),
        Place::Admitted(seconds) => Ok(Json(
            json!({ "status": "admitted", "seconds_left": seconds }),
        )),
        Place::NotInQueue => Err(ApiError::NotInQueue),
        Place::AlreadyBought => Err(ApiError::AlreadyBought),
        Place::SoldOut => Err(ApiError::SoldOut),
        Place::NoQueue => Err(ApiError::NotFound),
        Place::NoStockData => Err(unknown_event(app, event_id).await?),
    }
}

#[derive(Serialize, sqlx::FromRow)]
struct Order {
    order_id: i64,
    event_id: i64,
    created_at: DateTime<Utc>,
}

async fn user_orders(
    State(app): State<App>,
    user_id: Result<Path<String>, PathRejection>,
) -> Result<Json<Vec<Order>>, ApiError> {
    // Nobody can have a user_id that is not text (%FF) or contains NUL, and PostgreSQL refuses to even search for it.
    let user_id = match user_id {
        Ok(Path(user_id)) if user_id.is_empty() => return Err(ApiError::NotFound), // /users//orders
        Ok(Path(user_id)) if !user_id.contains('\0') => user_id,
        _ => return Ok(Json(vec![])),
    };
    let orders = sqlx::query_as(
        "SELECT id AS order_id, event_id, created_at FROM orders WHERE user_id = $1 ORDER BY id",
    )
    .bind(user_id)
    .fetch_all(&app.db)
    .await?;
    Ok(Json(orders))
}

async fn reset(State(app): State<App>) -> Result<Json<Value>, ApiError> {
    sqlx::query("DELETE FROM orders").execute(&app.db).await?;
    app.stock.rebuild(&app.db).await?;
    Ok(Json(json!({ "ok": true })))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn event_id_is_digits_only() {
        for (text, expected) in [
            ("1", Some(1)),
            ("007", Some(7)),
            ("9223372036854775807", Some(i64::MAX)),
            ("9223372036854775808", None),
        ] {
            assert_eq!(EventId::parse(text).unwrap().0, expected, "{text}");
        }
        for text in ["", "abc", "+1", "-1", " 1", "1.0", "１"] {
            assert_eq!(
                EventId::parse(text).err(),
                Some(ApiError::NotFound),
                "{text}"
            );
        }
    }

    #[test]
    fn user_id_that_is_valid() {
        let longest = "票".repeat(64);
        for user_id in ["u1", " ", "a\nb", longest.as_str()] {
            let body = json!({ "user_id": user_id, "other": 1 }).to_string();
            assert_eq!(read_user_id(body.as_bytes()).as_deref(), Some(user_id));
        }
        // One character written as a full surrogate pair.
        assert_eq!(
            read_user_id(br#"{"user_id": "\ud83c\udfab"}"#).as_deref(),
            Some("🎫")
        );
    }

    #[test]
    fn user_id_that_is_not_valid() {
        let too_long = json!({ "user_id": "a".repeat(65) }).to_string();
        for body in [
            "",
            "{",
            "null",
            "{}",
            r#"["u1"]"#,
            r#"{"user_id": null}"#,
            r#"{"user_id": 1}"#,
            r#"{"user_id": ""}"#,
            r#"{"user_id": "u\u0000"}"#,
            r#"{"user_id": "u\ud800"}"#,
            too_long.as_str(),
        ] {
            assert_eq!(read_user_id(body.as_bytes()), None, "{body}");
        }
        assert_eq!(read_user_id(b"{\"user_id\": \"\xff\"}"), None);
    }
}
