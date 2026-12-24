# Only for measuring the image size (docs/RESULTS.md). Build from the repo root: docker build -f rust/Dockerfile .
FROM rust:1.100.1-slim-trixie AS build
WORKDIR /app
COPY shared shared
COPY rust rust
RUN cargo build --release --locked --manifest-path rust/Cargo.toml

# The SQL and Lua files are compiled into the program, so it is the only file needed.
FROM debian:trixie-slim
COPY --from=build /app/rust/target/release/ticket-duel /usr/local/bin/
USER nobody
CMD ["ticket-duel"]
