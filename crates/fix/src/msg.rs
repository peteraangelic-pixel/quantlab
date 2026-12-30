//! Budowanie i parsowanie ramek FIX 4.4 (separator SOH = 0x01).

pub const SOH: u8 = 0x01;

/// Sparsowana wiadomość FIX — pola w oryginalnej kolejności (istotne dla
/// grup powtarzalnych, np. wpisów market data).
#[derive(Debug)]
pub struct RawMsg {
    pub fields: Vec<(u32, String)>,
}

impl RawMsg {
    pub fn get(&self, tag: u32) -> Option<&str> {
        self.fields
            .iter()
            .find(|(t, _)| *t == tag)
            .map(|(_, v)| v.as_str())
    }

    pub fn msg_type(&self) -> &str {
        self.get(35).unwrap_or("")
    }
}

fn push_field(buf: &mut Vec<u8>, tag: u32, val: &str) {
    buf.extend_from_slice(tag.to_string().as_bytes());
    buf.push(b'=');
    buf.extend_from_slice(val.as_bytes());
    buf.push(SOH);
}

/// Składa kompletną ramkę: nagłówek (8, 9), body od 35 wzwyż, suma 10.
#[allow(clippy::too_many_arguments)]
pub fn build(
    msg_type: &str,
    seq: u64,
    sender_comp_id: &str,
    target_comp_id: &str,
    sender_sub_id: &str,
    target_sub_id: &str,
    body: &[(u32, String)],
) -> Vec<u8> {
    let sending_time = chrono::Utc::now().format("%Y%m%d-%H:%M:%S%.3f").to_string();
    let mut b = Vec::with_capacity(256);
    push_field(&mut b, 35, msg_type);
    push_field(&mut b, 49, sender_comp_id);
    push_field(&mut b, 56, target_comp_id);
    push_field(&mut b, 34, &seq.to_string());
    push_field(&mut b, 52, &sending_time);
    push_field(&mut b, 50, sender_sub_id);
    push_field(&mut b, 57, target_sub_id);
    for (t, v) in body {
        push_field(&mut b, *t, v);
    }

    let mut msg = Vec::with_capacity(b.len() + 32);
    msg.extend_from_slice(b"8=FIX.4.4\x01");
    msg.extend_from_slice(format!("9={}\x01", b.len()).as_bytes());
    msg.extend_from_slice(&b);
    let cksum: u32 = msg.iter().map(|&x| x as u32).sum::<u32>() % 256;
    msg.extend_from_slice(format!("10={cksum:03}\x01").as_bytes());
    msg
}

pub fn parse(bytes: &[u8]) -> RawMsg {
    let mut fields = Vec::new();
    for part in bytes.split(|&b| b == SOH) {
        if part.is_empty() {
            continue;
        }
        if let Some(eq) = part.iter().position(|&b| b == b'=') {
            let tag = std::str::from_utf8(&part[..eq])
                .ok()
                .and_then(|s| s.parse::<u32>().ok());
            let val = String::from_utf8_lossy(&part[eq + 1..]).into_owned();
            if let Some(tag) = tag {
                fields.push((tag, val));
            }
        }
    }
    RawMsg { fields }
}

/// Parsuje SendingTime (52) "YYYYMMDD-HH:MM:SS[.sss]" → epoch ms (UTC).
pub fn parse_sending_time(s: &str) -> Option<i64> {
    let fmt = if s.contains('.') {
        "%Y%m%d-%H:%M:%S%.f"
    } else {
        "%Y%m%d-%H:%M:%S"
    };
    chrono::NaiveDateTime::parse_from_str(s, fmt)
        .ok()
        .map(|dt| dt.and_utc().timestamp_millis())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip() {
        let bytes = build(
            "A",
            1,
            "s",
            "cServer",
            "QUOTE",
            "QUOTE",
            &[(98, "0".into())],
        );
        let msg = parse(&bytes);
        assert_eq!(msg.msg_type(), "A");
        assert_eq!(msg.get(34), Some("1"));
        assert_eq!(msg.get(98), Some("0"));
        // suma kontrolna: 3 cyfry
        assert_eq!(msg.get(10).map(|v| v.len()), Some(3));
    }

    #[test]
    fn sending_time() {
        assert_eq!(
            parse_sending_time("20260714-21:45:08.875"),
            Some(1_784_065_508_875_i64)
        );
    }
}
