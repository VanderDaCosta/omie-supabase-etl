"""Lê a tabela de metas do Google Sheets e grava no Supabase.
Baixa a aba do Google Sheets via endpoint público de exportação CSV:
    https://docs.google.com/spreadsheets/d/<SHEET_ID>/export?format=csv&gid=<GID>
Pré-requisito: a planilha deve estar como "Qualquer pessoa com o link" (visualização)
ou publicada na web.
Uso (exemplo):
    python 1-Metas_tabela.py --sheet-url "<URL>" --gid 0
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import time
from io import StringIO
from typing import Any, Optional

import pandas as pd
import requests
from supabase import create_client

from config import obrigatoria
from comum import sincronizar


# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================


DEFAULT_SHEET_URL = obrigatoria("METAS_SHEET_URL")


def _extract_sheet_id(sheet_url: str) -> str:
    match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", sheet_url)
    if not match:
        raise ValueError(
            "Não consegui extrair o SHEET_ID da URL. "
            "Use um link no formato: https://docs.google.com/spreadsheets/d/<ID>/..."
        )
    return match.group(1)


def _build_csv_export_url(sheet_id: str, gid: int) -> str:
    # endpoint de exportação (sem autenticação se a planilha estiver pública/publicada)
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"


def _is_probably_html(text: str) -> bool:
    head = (text or "").lstrip()[:200].lower()
    return head.startswith("<!doctype html") or head.startswith("<html")


def _download_csv_bytes_via_curl(export_url: str, timeout_seconds: int) -> bytes:
    """Baixa bytes usando curl (Windows costuma confiar no proxy/certs corporativos).

    - Não depende do OpenSSL do Python.
    - Necessita que curl esteja disponível (Windows 10/11 normalmente tem curl.exe).
    """

    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise FileNotFoundError("curl nao encontrado no PATH")

    # --fail: retorna erro em HTTP 4xx/5xx
    # -L: segue redirects
    # --max-time: timeout total
    completed = subprocess.run(
        [
            curl,
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--max-time",
            str(int(max(1, timeout_seconds))),
            export_url,
        ],
        capture_output=True,
        check=False,
    )

    if completed.returncode != 0:
        stderr = (completed.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(stderr or f"curl falhou (code={completed.returncode})")

    return completed.stdout or b""


def download_sheet_as_dataframe(
    sheet_url: str,
    gid: int,
    *,
    timeout_seconds: int = 60,
    max_retries: int = 3,
    request_delay_seconds: float = 0.0,
    verify_ssl: bool = True,
    user_agent: Optional[str] = None,
) -> pd.DataFrame:
    sheet_id = _extract_sheet_id(sheet_url)
    export_url = _build_csv_export_url(sheet_id, gid)
    print(f"Baixando: {export_url}")

    headers: dict[str, str] = {}
    if user_agent:
        headers["User-Agent"] = user_agent

    resp: requests.Response | None = None
    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            if request_delay_seconds > 0:
                time.sleep(request_delay_seconds)

            resp = requests.get(
                export_url,
                headers=headers,
                timeout=timeout_seconds,
                verify=verify_ssl,
            )
            resp.raise_for_status()
            break
        except requests.exceptions.SSLError as e:
            # Fallback: tenta baixar via curl (stack do Windows geralmente funciona onde Power BI/navegador funcionam).
            try:
                raw = _download_csv_bytes_via_curl(export_url, timeout_seconds=timeout_seconds)
                # Google costuma retornar UTF-8; aceita BOM.
                text = raw.decode("utf-8-sig", errors="replace")
                if _is_probably_html(text):
                    raise RuntimeError(
                        "O Google Sheets retornou HTML (login/permissão), não CSV.\n\n"
                        f"URL de export usada: {export_url}"
                    )
                return _ler_csv(text)
            except Exception:
                raise RuntimeError(
                    "Falha SSL ao acessar docs.google.com (comum em redes com proxy/firewall).\n\n"
                    "Tente novamente (sem proxy), ou rode com: --no-verify-ssl (apenas para diagnosticar).\n\n"
                    f"URL de export usada: {export_url}"
                ) from e
        except Exception as e:
            last_error = e
            if attempt < max_retries:
                time.sleep(2**attempt)
            else:
                # Ajuda mais útil para casos comuns de planilha privada
                status = getattr(getattr(e, "response", None), "status_code", None)
                if status in (401, 403):
                    raise RuntimeError(
                        "A planilha não está acessível via export público (HTTP 401/403).\n\n"
                        "Verifique se ela está como 'Qualquer pessoa com o link' (visualização) "
                        "e se a sua conta/rede não está bloqueando o acesso.\n\n"
                        f"URL de export usada: {export_url}"
                    ) from e
                raise RuntimeError(f"Falha ao baixar a planilha apos {max_retries} tentativas: {e}") from e

    if resp is None:
        raise RuntimeError(f"Falha ao baixar a planilha: {last_error}")

    # Às vezes o Google retorna HTML de login/consentimento
    text = resp.text or ""
    if _is_probably_html(text):
        raise RuntimeError(
            "O Google Sheets retornou uma página HTML (provavelmente login/permissão), "
            "não um CSV. Para baixar sem autenticação, ajuste a planilha para 'Qualquer pessoa com o link' "
            "(visualização) OU publique na web.\n\n"
            f"URL de export usada: {export_url}"
        )

    return _ler_csv(text)


def _coluna_meta(nome: Any) -> bool:
    return str(nome).strip().lower().replace(" ", "_") == "valor_da_meta"


def _ler_csv(texto: str) -> pd.DataFrame:
    """Lê o valor da meta como texto: o pandas leria 1.689 (milhar) como 1,689."""
    colunas = pd.read_csv(StringIO(texto), nrows=0).columns
    return pd.read_csv(StringIO(texto), dtype={c: str for c in colunas if _coluna_meta(c)})


def salvar_no_supabase(df: pd.DataFrame, remover_ausentes: bool = True) -> None:
    """Grava as metas; o id é o número da linha na planilha."""
    df = df.dropna(how="all").copy()
    df.columns = [col.strip().lower().replace(" ", "_") for col in df.columns]

    # Data brasileira DD/MM/AAAA → ISO
    if "data" in df.columns:
        df["data"] = pd.to_datetime(df["data"], dayfirst=True, errors="coerce").dt.strftime("%Y-%m-%d")

    # "R$ 1.234.567,00" → 1234567.00
    if "valor_da_meta" in df.columns:
        df["valor_da_meta"] = pd.to_numeric(
            df["valor_da_meta"]
            .str.replace(r"[R$\s]", "", regex=True)
            .str.replace(".", "", regex=False)
            .str.replace(",", ".", regex=False),
            errors="coerce",
        )

    df.insert(0, "id", range(1, len(df) + 1))
    sincronizar(supabase_client, "metas", df, "id", remover_ausentes=remover_ausentes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Baixa metas do Google Sheets e salva no Supabase")
    parser.add_argument(
        "--sheet-url",
        default=DEFAULT_SHEET_URL,
        help="URL da planilha do Google (link completo).",
    )
    parser.add_argument(
        "--gid",
        type=int,
        default=0,
        help="GID da aba (padrão: 0).",
    )
    parser.add_argument(
        "--no-full-refresh",
        action="store_false",
        dest="completo",
        help="Insere/atualiza sem remover metas ausentes.",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=60,
        help="Timeout do download em segundos.",
    )
    parser.add_argument(
        "--no-verify-ssl",
        action="store_true",
        help="Desativa verificação SSL (use só se a rede/proxy estiver quebrando o download).",
    )

    args = parser.parse_args(argv)

    try:
        df = download_sheet_as_dataframe(
            args.sheet_url,
            args.gid,
            timeout_seconds=args.timeout_seconds,
            verify_ssl=not args.no_verify_ssl,
        )
        salvar_no_supabase(df, remover_ausentes=args.completo)
        return 0
    except Exception as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
