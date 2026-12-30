# -*- coding: utf-8 -*-
import json
import os
import subprocess
import sys
import typing as t

import requests
import pandas as pd
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import urlparse, urljoin, urlunparse, urlencode, parse_qsl
from supabase import create_client

from config import obrigatoria
from comum import ColetaIncompleta, sincronizar

# Configura UTF-8 no Windows para suportar caracteres especiais
if os.name == 'nt':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# =========================
# Configurações
# =========================
PIPERUN_BASE_URL = "https://api.pipe.run/v1/"
PIPERUN_TOKEN = obrigatoria("PIPERUN_TOKEN")
DEFAULT_TIMEOUT = 30  # tempo em segundos
MAX_RETRIES = 3

# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

TABELA_DEALS = "piperun_deals"
TABELA_STAGES = "piperun_stages"

HEADERS = {
    "accept": "application/json",
}

if PIPERUN_TOKEN:
    HEADERS["token"] = PIPERUN_TOKEN



# =========================
# Session HTTP (sem TLS forçado — mais rápido, sem fallback PowerShell)
# =========================
def _build_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)

    retry_strategy = Retry(
        total=2,
        backoff_factor=0.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
    )
    # Usa HTTPAdapter padrão (sem forçar TLS 1.2)
    # Isso evita o fallback para PowerShell em redes que funcionam com TLS padrão.
    adapter = HTTPAdapter(max_retries=retry_strategy)
    s.mount("https://", adapter)
    s.headers["Connection"] = "keep-alive"
    return s


session = _build_session()


def _ensure_auth() -> None:
    session.headers["token"] = PIPERUN_TOKEN
    session.headers.pop("Authorization", None)


# =========================
# Utilidades HTTP
# =========================
def _request_json(url: str, timeout: int = DEFAULT_TIMEOUT) -> t.Dict[str, t.Any]:
    _ensure_auth()
    print(f"   [GET] {url[:80]}...", end="", flush=True)
    try:
        resp = session.get(url, timeout=timeout)
        if resp.status_code >= 400:
            try:
                err = resp.json()
            except Exception:
                err = resp.text
            raise RuntimeError(f"HTTP {resp.status_code} for {url}: {err}")
        result = t.cast(t.Dict[str, t.Any], resp.json())
        print(f" [OK] ({len(str(result)) // 1000}KB)", flush=True)
        return result
    except requests.exceptions.SSLError as e:
        # Fallback PowerShell apenas em SSLError (Windows)
        if os.name == "nt":
            try:
                print(f" [RETRY_PS]", flush=True)
                return _request_json_via_powershell(url, timeout=timeout)
            except Exception as ps_err:
                raise RuntimeError(f"Falha crítica na requisição {url}: {ps_err}")
        print(f" [FAIL_SSL]", flush=True)
        raise RuntimeError(f"SSLError ao requisitar {url}: {e}")
    except requests.exceptions.RequestException as e:
        print(f" [FAIL] {str(e)[:50]}", flush=True)
        raise RuntimeError(f"Falha ao requisitar {url}: {e}")


def _request_json_via_powershell(url: str, timeout: int = DEFAULT_TIMEOUT) -> t.Dict[str, t.Any]:
    """Fallback de rede para Windows usando WinHTTP (PowerShell) quando SSLError ocorrer."""

    def _ps_escape(value: str) -> str:
        return value.replace("'", "''")

    headers = {
        "Accept": "application/json",
        "token": t.cast(str, session.headers.get("token", "")),
    }
    headers = {k: v for k, v in headers.items() if v}

    header_lines = ["$h = @{}"]
    for k, v in headers.items():
        header_lines.append(f"$h['{_ps_escape(k)}'] = '{_ps_escape(v)}'")

    ps = "\n".join([
        "$ErrorActionPreference = 'Stop'",
        *header_lines,
        "try {",
        f"  $resp = Invoke-WebRequest -UseBasicParsing -Method GET -Uri '{_ps_escape(url)}' -Headers $h -TimeoutSec {int(timeout)}",
        "  $resp.Content",
        "} catch {",
        "  $body = ''",
        "  $status = $null",
        "  if ($_.Exception -and $_.Exception.Response) {",
        "    $status = [int]$_.Exception.Response.StatusCode",
        "    try {",
        "      $stream = $_.Exception.Response.GetResponseStream()",
        "      if ($stream) { $reader = New-Object System.IO.StreamReader($stream); $body = $reader.ReadToEnd() }",
        "    } catch { $body = '' }",
        "  }",
        "  $errObj = @{ __piperun_ps_error = $true; status = $status; body = $body; message = $_.Exception.Message }",
        "  $errObj | ConvertTo-Json -Compress",
        "}",
    ])

    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps],
        capture_output=True,
        text=True,
        timeout=timeout + 10,
    )

    if completed.returncode != 0:
        stderr = (completed.stderr or "").strip()
        stdout = (completed.stdout or "").strip()
        raise RuntimeError(
            f"PowerShell falhou (code={completed.returncode}). stdout={stdout[:300]} stderr={stderr[:300]}"
        )

    raw = (completed.stdout or "").strip()
    try:
        parsed = t.cast(t.Dict[str, t.Any], json.loads(raw))
        if parsed.get("__piperun_ps_error"):
            raise RuntimeError(f"HTTP {parsed.get('status')} for {url}: {parsed.get('body') or parsed.get('message')}")
        return parsed
    except json.JSONDecodeError as e:
        raise RuntimeError(f"Resposta não é JSON válido (PowerShell). Erro: {e}. Body: {raw[:300]}")


def fetch_page_data(url: str) -> t.Tuple[t.List[t.Dict[str, t.Any]], t.Optional[str], int]:
    """Retorna (registros, url da próxima página, total informado pela API ou 0)."""
    payload = _request_json(url)
    data = payload.get("data") or []
    meta = payload.get("meta") or {}
    total = int(meta.get("total") or 0)

    # 1) Padrão links
    next_link = (meta.get("links") or {}).get("next")
    if next_link:
        return data, urljoin(url, next_link), total

    # 2) Padrão cursor (PipeRun)
    next_cursor = (meta.get("cursor") or {}).get("next")
    if next_cursor:
        return data, _set_query_param(url, "cursor", str(next_cursor)), total

    # 3) Padrão número de página
    atual, ultima = int(meta.get("current_page") or 0), int(meta.get("total_pages") or meta.get("last_page") or 0)
    if 0 < atual < ultima:
        return data, _set_query_param(url, "page", str(atual + 1)), total
    return data, None, total


def _set_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    query_items = [(k, v) for (k, v) in parse_qsl(parsed.query, keep_blank_values=True) if k != key]
    query_items.append((key, value))
    new_query = urlencode(query_items)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))


def fetch_all(url: str) -> t.Tuple[t.List[t.Dict[str, t.Any]], bool]:
    """Busca todas as páginas. O 2º valor diz se o total informado pela API foi atingido."""
    linhas: t.Dict[str, t.Dict[str, t.Any]] = {}
    visitadas: set = set()
    total = 0
    next_url: t.Optional[str] = url
    while next_url and next_url not in visitadas:
        visitadas.add(next_url)
        pagina, next_url, total_pagina = fetch_page_data(next_url)
        total = total_pagina or total
        if not pagina:
            break
        for linha in pagina:
            linhas[str(linha.get("id"))] = linha
    print(f"   [OK] {len(linhas)} registros (total informado: {total or 'não informado'})")
    if len(linhas) < total:
        raise ColetaIncompleta(f"PipeRun: vieram {len(linhas)} de {total} registros.")
    return list(linhas.values()), total > 0


def list_to_dataframe(rows: t.List[t.Dict[str, t.Any]]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


# =========================
# Endpoints específicos
# =========================
def get_stages() -> t.Tuple[pd.DataFrame, bool]:
    rows, completo = fetch_all(urljoin(PIPERUN_BASE_URL, "stages"))
    df = list_to_dataframe(rows)
    if "name" in df.columns:
        df = df.rename(columns={"name": "stage_name"})
    if "id" in df.columns:
        df["id"] = df["id"].astype(str)
    return df, completo


def get_deals() -> t.Tuple[pd.DataFrame, bool]:
    print(f"   [LOAD] Deals", end="", flush=True)
    url = urljoin(PIPERUN_BASE_URL, "deals")
    rows, completo = fetch_all(url)
    df = list_to_dataframe(rows)

    if df.empty:
        return df, completo

    print(f"\n   [CONV] Convertendo tipos...", end="", flush=True)

    to_int_cols = [
        "id", "type_reference", "account_id", "pipeline_id", "owner_id",
        "stage_id", "person_id", "company_id", "lost_reason_id", "origin_id",
        "started_in_stage_id", "status", "deleted", "freezed", "order", "lead_time",
    ]
    to_float_cols = ["value", "value_mrr", "temperature", "probability"]
    to_datetime_cols = [
        "created_at", "closed_at", "updated_at", "last_stage_updated_at",
        "last_contact_at", "stage_changed_at", "frozen_at",
    ]
    to_date_cols = ["probably_closed_at"]

    for c in [c for c in to_int_cols if c in df.columns]:
        df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")

    for c in [c for c in to_float_cols if c in df.columns]:
        df[c] = pd.to_numeric(df[c], errors="coerce")

    for c in [c for c in to_datetime_cols if c in df.columns]:
        df[c] = pd.to_datetime(df[c], errors="coerce")

    for c in [c for c in to_date_cols if c in df.columns]:
        df[c] = pd.to_datetime(df[c], errors="coerce").dt.date

    for c in [c for c in ["hash", "rdstation_reference", "reference", "title", "reason_close", "description", "observation"] if c in df.columns]:
        df[c] = df[c].astype("string")

    if "stage_id" in df.columns:
        df["stage_id"] = pd.to_numeric(df["stage_id"], errors="coerce").astype("string")

    print(f" [OK]", flush=True)
    return df, completo


def _sanitize_win1252(value: t.Any) -> t.Any:
    """Remove caracteres incompatíveis com WIN1252 (ex: emojis, símbolos matemáticos suplementares).
    Evita o erro ODBC 22P05 ao ler os dados no Power BI via driver PostgreSQL.
    """
    if not isinstance(value, str):
        return value
    return value.encode("cp1252", errors="ignore").decode("cp1252")


def salvar_no_supabase(df: pd.DataFrame, tabela: str, completo: bool) -> None:
    """Grava por id. Só remove ausentes se a API confirmou que a lista veio completa."""
    df = df.copy()
    # Remove caracteres fora do WIN1252 para evitar erro ODBC 22P05 no Power BI
    for col in df.columns:
        if pd.api.types.is_string_dtype(df[col]):
            df[col] = df[col].apply(_sanitize_win1252)
    if not completo:
        print(f"  [AVISO] A API não informou o total de '{tabela}'; excluídos no PipeRun não serão removidos.")
    sincronizar(supabase_client, tabela, df, "id", remover_ausentes=completo)


# =========================
# Main
# =========================
def main() -> None:
    print("Iniciando coleta PipeRun (Stages + Deals)")
    df_stages, stages_completo = get_stages()
    df_deals, deals_completo = get_deals()
    if df_stages.empty or df_deals.empty:
        raise ColetaIncompleta("PipeRun não devolveu stages ou deals; nada foi gravado.")
    salvar_no_supabase(df_stages, TABELA_STAGES, stages_completo)
    salvar_no_supabase(df_deals, TABELA_DEALS, deals_completo)


if __name__ == "__main__":
    main()
