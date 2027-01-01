//! Every answer that is not a success.
//!
//! Django raises exceptions, and handler500 catches what nobody else did. Rust has no exceptions: a function that can
//! fail returns `Result<Value, Error>`, and the compiler does not let the caller ignore the error.

use axum::Json;
use axum::http::{HeaderValue, StatusCode, header};
use axum::response::{IntoResponse, Response};
use serde_json::json;

#[derive(Debug, PartialEq)]
pub enum ApiError {
    BadRequest,
    NotFound,
    /// Holds the method that is allowed.
    MethodNotAllowed(&'static str),
    AlreadyBought,
    SoldOut,
    NotAdmitted,
    NotInQueue,
    /// Holds the reason, which goes to the log and never to the client.
    Internal(String),
}

/// Needed for `?` in `main`, whose error type accepts anything that implements this standard trait.
impl std::error::Error for ApiError {}

impl std::fmt::Display for ApiError {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}

/// Lets a handler return an `ApiError`: axum calls this to make the HTTP response.
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        // `match` must cover every variant. Adding one to the enum without an answer here does not compile.
        let (status, code) = match &self {
            Self::BadRequest => (StatusCode::BAD_REQUEST, "bad_request"),
            Self::NotFound => (StatusCode::NOT_FOUND, "not_found"),
            Self::MethodNotAllowed(_) => (StatusCode::METHOD_NOT_ALLOWED, "method_not_allowed"),
            Self::AlreadyBought => (StatusCode::CONFLICT, "already_bought"),
            Self::SoldOut => (StatusCode::CONFLICT, "sold_out"),
            Self::NotAdmitted => (StatusCode::FORBIDDEN, "not_admitted"),
            Self::NotInQueue => (StatusCode::NOT_FOUND, "not_in_queue"),
            Self::Internal(reason) => {
                eprintln!("internal error: {reason}");
                (StatusCode::INTERNAL_SERVER_ERROR, "internal_error")
            }
        };
        let mut response = (status, Json(json!({ "error": code }))).into_response();
        if let Self::MethodNotAllowed(allowed) = self {
            response
                .headers_mut()
                .insert(header::ALLOW, HeaderValue::from_static(allowed));
        }
        response
    }
}

// With these two, `?` turns a database or Redis error into a 500 by itself.

impl From<sqlx::Error> for ApiError {
    fn from(error: sqlx::Error) -> Self {
        Self::Internal(format!("database: {error}"))
    }
}

impl From<redis::RedisError> for ApiError {
    fn from(error: redis::RedisError) -> Self {
        Self::Internal(format!("redis: {error}"))
    }
}
