//! Raportowanie: snapshoty statystyk do JSONL + okresowy raport tekstowy
//! przez lokalny LLM (LM Studio, endpoint OpenAI-compatible). LLM wyłącznie
//! OPISUJE stan sesji — nigdy nie generuje decyzji handlowych (DECISIONS.md).
//! Wywołania przez `curl` w subprocesie (zero nowych zależności TLS/HTTP);
//! każda awaria LLM jest logowana i ignorowana — nie zatrzymuje handlu.

use std::io::Write as _;
use std::process::{Command, Stdio};

use anyhow::{Context, Result};
use serde_json::{json, Value};

pub fn append_jsonl(path: &str, mut v: Value) -> Result<()> {
    v["ts_ms"] = json!(chrono::Utc::now().timestamp_millis());
    if let Some(dir) = std::path::Path::new(path).parent() {
        std::fs::create_dir_all(dir).ok();
    }
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .with_context(|| format!("otwarcie {path}"))?;
    writeln!(f, "{v}")?;
    Ok(())
}

fn curl_json(args: &[&str], body: Option<&Value>) -> Result<Value> {
    let mut cmd = Command::new("curl");
    cmd.args(["-s", "--max-time", "180"]);
    cmd.args(args);
    cmd.stdout(Stdio::piped()).stderr(Stdio::null());
    if let Some(b) = body {
        cmd.args(["-H", "Content-Type: application/json", "-d", "@-"]);
        cmd.stdin(Stdio::piped());
        let mut child = cmd.spawn().context("start curl")?;
        child
            .stdin
            .take()
            .context("stdin curl")?
            .write_all(b.to_string().as_bytes())?;
        let out = child.wait_with_output()?;
        anyhow::ensure!(out.status.success(), "curl status {:?}", out.status);
        Ok(serde_json::from_slice(&out.stdout)?)
    } else {
        let out = cmd.output().context("curl")?;
        anyhow::ensure!(out.status.success(), "curl status {:?}", out.status);
        Ok(serde_json::from_slice(&out.stdout)?)
    }
}

/// Znajduje w LM Studio model o id zawierającym `hint` (np. "gemma-3-4b").
fn find_model(base_url: &str, hint: &str) -> Result<String> {
    let v = curl_json(&[&format!("{base_url}/v1/models")], None)?;
    let models = v["data"].as_array().context("brak data w /v1/models")?;
    models
        .iter()
        .filter_map(|m| m["id"].as_str())
        .find(|id| id.contains(hint))
        .map(str::to_string)
        .with_context(|| format!("brak modelu zawierającego '{hint}' w LM Studio"))
}

/// Blokujące (uruchamiać przez spawn_blocking): prosi LLM o zwięzły raport
/// po polsku na bazie snapshotu statystyk. Zwraca Err — wołający loguje
/// i jedzie dalej.
pub fn llm_report(base_url: &str, model_hint: &str, stats: &Value) -> Result<String> {
    let model = find_model(base_url, model_hint)?;
    let body = json!({
        "model": model,
        "temperature": 0.2,
        "max_tokens": 500,
        "messages": [
            {"role": "system", "content":
                "Jesteś asystentem raportującym stan sesji agentów tradingowych \
                 na koncie DEMO. Piszesz po polsku, zwięźle (maks. 10 zdań), \
                 rzeczowo. NIE wydajesz żadnych rekomendacji ani decyzji \
                 handlowych — wyłącznie opisujesz liczby i anomalie."},
            {"role": "user", "content": format!(
                "Snapshot statystyk sesji (JSON):\n{stats}\n\nNapisz krótki \
                 raport: co robią agenci, PnL netto per agent, liczba \
                 transakcji, czy widać anomalie (np. agent bez transakcji, \
                 rozjazd live vs paper-twin, stany niepewne)." )}
        ]
    });
    let v = curl_json(&[&format!("{base_url}/v1/chat/completions")], Some(&body))?;
    v["choices"][0]["message"]["content"]
        .as_str()
        .map(str::to_string)
        .with_context(|| format!("niepoprawna odpowiedź LLM: {v}"))
}

/// Blokujące: jedna runda decyzyjna areny LLM — dokładny id modelu,
/// duży budżet tokenów (modele "myślące" rozumują przed JSON-em).
/// Zwraca surowy tekst odpowiedzi; parsowanie po stronie llm::parse_decision.
pub fn llm_decide(base_url: &str, model: &str, system: &str, user: &str) -> Result<String> {
    let body = json!({
        "model": model,
        "temperature": 0.2,
        "max_tokens": 4096,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
    });
    let v = curl_json(&[&format!("{base_url}/v1/chat/completions")], Some(&body))?;
    v["choices"][0]["message"]["content"]
        .as_str()
        .map(str::to_string)
        .with_context(|| format!("niepoprawna odpowiedź LLM: {v}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn append_jsonl_dopisuje_ts() {
        let dir = std::env::temp_dir().join("runner_report_test");
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("t.jsonl");
        let path = path.to_str().unwrap();
        let _ = std::fs::remove_file(path);
        append_jsonl(path, json!({"a": 1})).unwrap();
        append_jsonl(path, json!({"a": 2})).unwrap();
        let txt = std::fs::read_to_string(path).unwrap();
        let lines: Vec<Value> = txt
            .lines()
            .map(|l| serde_json::from_str(l).unwrap())
            .collect();
        assert_eq!(lines.len(), 2);
        assert!(lines[0]["ts_ms"].as_i64().unwrap() > 0);
        assert_eq!(lines[1]["a"], 2);
    }

    #[test]
    fn raport_llm_pada_czysto_bez_serwera() {
        // Port 1 — nic nie słucha; oczekujemy Err, nie panic.
        let r = llm_report("http://127.0.0.1:1", "gemma", &json!({}));
        assert!(r.is_err());
    }
}
