//! End-to-end tests for the `last30days-core` binary's error paths.
//!
//! The Python bridge keeps one `serve` worker alive across calls. A
//! `status: error` reply fails only that call (a per-call fallback in `auto`
//! mode, an exception in forced `rust` mode) and the worker is reused. These
//! tests pin that a bad request yields exactly one error line, that replies are
//! flushed while stdin is still open, and that the worker keeps serving.

use std::io::{BufRead, BufReader, Write};
use std::process::{Command, Output, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

use serde_json::Value;

const BIN: &str = env!("CARGO_BIN_EXE_last30days-core");

fn run_with_stdin(args: &[&str], stdin: &str) -> Output {
    let mut child = Command::new(BIN)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn last30days-core");
    child
        .stdin
        .take()
        .expect("child stdin")
        .write_all(stdin.as_bytes())
        .expect("write requests to stdin");
    child.wait_with_output().expect("wait for last30days-core")
}

fn response_lines(output: &Output) -> Vec<Value> {
    String::from_utf8(output.stdout.clone())
        .expect("stdout is UTF-8")
        .lines()
        .map(|line| serde_json::from_str(line).expect("each stdout line is JSON"))
        .collect()
}

#[test]
fn serve_answers_bad_requests_with_errors_and_keeps_serving() {
    let requests = [
        "this is not json",
        "",
        r#"{"op":"no_such_op"}"#,
        r#"{"op":"dedupe_indices","entries":[]}"#,
        r#"{"op":"dedupe_indices","entries":[],"threshold":1.5}"#,
        r#"{"op":"ping"}"#,
    ]
    .join("\n");

    let output = run_with_stdin(&["serve"], &format!("{requests}\n"));
    assert!(
        output.status.success(),
        "serve should exit cleanly at EOF after bad requests: {output:?}"
    );

    let responses = response_lines(&output);
    let statuses: Vec<&str> = responses
        .iter()
        .map(|resp| resp["status"].as_str().expect("status is a string"))
        .collect();
    assert_eq!(
        statuses,
        ["error", "error", "error", "error", "ok"],
        "one response per non-blank line, in order: {responses:?}"
    );
    for resp in &responses[..4] {
        assert!(
            resp["message"].as_str().is_some_and(|m| !m.is_empty()),
            "error responses carry a message: {resp}"
        );
    }
    assert_eq!(
        responses[4]["protocol"], 1,
        "ping after errors still reports the protocol: {}",
        responses[4]
    );
}

#[test]
fn serve_replies_to_each_line_before_stdin_closes() {
    let mut child = Command::new(BIN)
        .arg("serve")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn last30days-core");
    let mut stdin = child.stdin.take().expect("child stdin");
    let stdout = child.stdout.take().expect("child stdout");

    let (tx, rx) = mpsc::channel();
    let reader = thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            if tx.send(line.expect("read stdout line")).is_err() {
                break;
            }
        }
    });

    let ping = b"{\"op\":\"ping\"}\n".as_slice();
    let invalid_utf8 = b"{\"op\":\"extract_entities\",\"text\":\"\xff\"}\n";
    for (request, expected) in [
        (b"not json\n".as_slice(), "error"),
        (ping, "ok"),
        (invalid_utf8, "error"),
        (ping, "ok"),
    ] {
        stdin.write_all(request).expect("write request");
        stdin.flush().expect("flush request");
        let line = rx
            .recv_timeout(Duration::from_secs(10))
            .expect("worker replies while stdin is still open");
        let resp: Value = serde_json::from_str(&line).expect("reply is JSON");
        assert_eq!(resp["status"], expected, "reply to {request:?}: {resp}");
        if expected == "ok" {
            assert_eq!(resp["protocol"], 1, "ping reply: {resp}");
        } else {
            assert!(
                resp["message"].as_str().is_some_and(|m| !m.is_empty()),
                "error reply lacks a message: {resp}"
            );
        }
    }

    drop(stdin);
    let status = child.wait().expect("wait for last30days-core");
    reader.join().expect("join stdout reader");
    assert!(status.success(), "serve exits cleanly at EOF: {status:?}");
}

#[test]
fn no_subcommand_runs_the_serve_loop() {
    let output = run_with_stdin(&[], "{\"op\":\"ping\"}\n{\"op\":\"ping\"}\n");
    assert!(
        output.status.success(),
        "default mode exits cleanly: {output:?}"
    );
    let responses = response_lines(&output);
    let statuses: Vec<&Value> = responses.iter().map(|resp| &resp["status"]).collect();
    assert_eq!(statuses, ["ok", "ok"], "both pings answered: {responses:?}");
}

#[test]
fn unknown_subcommand_fails_without_writing_stdout() {
    let output = run_with_stdin(&["frobnicate"], "");
    assert!(
        !output.status.success(),
        "an unknown subcommand must exit non-zero: {output:?}"
    );
    assert!(
        output.stdout.is_empty(),
        "an unknown subcommand writes nothing to stdout: {output:?}"
    );
}
