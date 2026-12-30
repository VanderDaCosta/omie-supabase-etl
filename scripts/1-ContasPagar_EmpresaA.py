import argparse
import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

# =======================================================================
# CONFIGURAÇÃO DOS PARÂMETROS DA API
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/financas/contapagar/"

APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")
# =======================================================================
# CONFIGURAÇÃO DO SUPABASE
# =======================================================================
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)

TABELA   = "contas_pagar_empresa_a"
ID_CAMPO = "ncodtitulo"          # PK da tabela nova (= codigo_lancamento_omie na API)


def _ddmmyyyy(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _date_window(lookback_days: int) -> tuple[str, str]:
    hoje  = date.today()
    inicio = hoje - timedelta(days=max(0, lookback_days))
    return _ddmmyyyy(inicio), _ddmmyyyy(hoje)


def _to_int(value: Any) -> Optional[int]:
    """Converte float-like (ex: 1234567890.0) para int. Retorna None se vazio."""
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (ValueError, TypeError):
        return None


def _fmt_date(value: Any) -> Optional[str]:
    """Converte data DD/MM/YYYY → YYYY-MM-DD (ISO). Retorna None se vazio/inválido."""
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        d, m, y = s.split("/")
        return f"{y}-{m.zfill(2)}-{d.zfill(2)}"
    except Exception:
        return s


# =======================================================================
# COLETA COMPLETA COM PAGINAÇÃO
# =======================================================================
def obter_todos_contas_pagar(pausa_s: float = 0.3, filtros: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    print("Iniciando coleta de Contas a Pagar (ListarContasPagar)...")
    return coletar_paginas(
        URL_BASE, "ListarContasPagar", APP_KEY, APP_SECRET,
        ("titulosEncontrados", "cadastros", "conta_pagar_cadastro"),
        param=filtros, pausa_s=pausa_s,
    )


# =======================================================================
# EXPANSÃO PARA DATAFRAME — nomenclatura nova (Supabase / Power BI)
#
#  API OMIE (snake_case)            →  Supabase / Power BI (n/c prefix)
#  ─────────────────────────────────────────────────────────────────────
#  codigo_lancamento_omie           →  ncodtitulo       (PK)
#  codigo_lancamento_integracao     →  ccodintitulo
#  numero_documento_fiscal          →  ncodnf
#  codigo_cliente_fornecedor        →  ncodfornecedor
#  cpf_cnpj_fornecedor              →  ccpfcnpjfornecedor
#  numero_parcela                   →  cnumtitulo
#  numero_documento                 →  cnumdocumento
#  status_titulo                    →  cstatus
#  codigo_categoria                 →  ccodcateg
#  observacao                       →  cobs
#  data_emissao                     →  ddtemissao
#  data_vencimento                  →  ddtvencimento
#  data_previsao                    →  ddtprevisao
#  data_pagamento                   →  ddtpagamento
#  data_entrada                     →  ddtregistro
#  valor_documento                  →  nvalortitulo
#  valor_pago                       →  nvalorpago
#  valor_desconto                   →  nvalordesconto
#  valor_juros                      →  nvalorjuros
#  valor_multa                      →  nvalormulta
#  valor_abatimento                 →  nvalorabatimento
#  id_conta_corrente                →  ncodcc
#  codigo_projeto                   →  ncodprojeto
#  codigo_vendedor                  →  ncodcomprador
#  distribuicao                     →  distribuicao
#  departamentos                    →  departamentos
#  codigo_barras_ficha_compensacao  →  codigo_barras
#  id_origem                        →  id_origem
#  retem_*                          →  retem_* (mesmos nomes)
#  info.cImpAPI                     →  info_cimpapi
#  info.dAlt                        →  info_dalt
#  info.dInc                        →  info_dinc
#  info.hAlt                        →  info_halt
#  info.hInc                        →  info_hinc
#  info.uAlt                        →  info_ualt
#  info.uInc                        →  info_uinc
# =======================================================================
def expandir_contas_pagar(registros: List[Dict[str, Any]]) -> pd.DataFrame:
    if not registros:
        return pd.DataFrame()

    _amostra = registros[0] if registros else {}
    if "cabecalho" in _amostra:
        print("  [INFO] Estrutura detectada: campos aninhados em 'cabecalho'")
    else:
        print("  [INFO] Estrutura detectada: campos no nivel raiz (snake_case)")

    rows: List[Dict[str, Any]] = []
    for reg in registros:
        src  = reg.get("cabecalho") or reg
        info = reg.get("info") or {}

        pk = src.get("codigo_lancamento_omie")
        if not pk:
            continue

        row: Dict[str, Any] = {
            # ── Identificadores ────────────────────────────────────────
            "ncodtitulo": _to_int(pk),
            "ccodintitulo": src.get("codigo_lancamento_integracao"),
            "ncodnf": src.get("numero_documento_fiscal"),
            "ncodfornecedor": _to_int(src.get("codigo_cliente_fornecedor")),
            "ccpfcnpjfornecedor": src.get("cpf_cnpj_fornecedor"),
            "cnumtitulo": src.get("numero_parcela"),
            "cnumdocumento": src.get("numero_documento"),
            "cstatus": src.get("status_titulo"),
            "ccodcateg": src.get("codigo_categoria"),
            "cobs": src.get("observacao"),
            # ── Datas ──────────────────────────────────────────────────
            "ddtemissao": _fmt_date(src.get("data_emissao")),
            "ddtvencimento": _fmt_date(src.get("data_vencimento")),
            "ddtprevisao": _fmt_date(src.get("data_previsao")),
            "ddtpagamento": _fmt_date(src.get("data_pagamento")),
            "ddtregistro": _fmt_date(src.get("data_entrada")),
            # ── Valores ────────────────────────────────────────────────
            "nvalortitulo": src.get("valor_documento"),
            "nvalorpago": src.get("valor_pago"),
            "nvalordesconto": src.get("valor_desconto"),
            "nvalorjuros": src.get("valor_juros"),
            "nvalormulta": src.get("valor_multa"),
            "nvalorabatimento": src.get("valor_abatimento"),
            # ── Outros campos ──────────────────────────────────────────
            "ncodcc": _to_int(src.get("id_conta_corrente")),
            "ncodprojeto": _to_int(src.get("codigo_projeto")),
            "ncodcomprador": _to_int(src.get("codigo_vendedor")),
            "distribuicao": json.dumps(src.get("distribuicao") or [], ensure_ascii=False),
            "departamentos": json.dumps(src.get("departamentos") or [], ensure_ascii=False),
            "codigo_barras": src.get("codigo_barras_ficha_compensacao"),
            "id_origem": src.get("id_origem"),
            # ── Retenções ──────────────────────────────────────────────
            "retem_cofins": src.get("retem_cofins"),
            "retem_csll": src.get("retem_csll"),
            "retem_inss": src.get("retem_inss"),
            "retem_ir": src.get("retem_ir"),
            "retem_iss": src.get("retem_iss"),
            "retem_pis": src.get("retem_pis"),
            # ── Info (para auditoria) ───────────────────────────────────────
            "info_cimpapi": info.get("cImpAPI"),
            "info_dalt": _fmt_date(info.get("dAlt")),
            "info_dinc": _fmt_date(info.get("dInc")),
            "info_halt": info.get("hAlt"),
            "info_hinc": info.get("hInc"),
            "info_ualt": info.get("uAlt"),
            "info_uinc": info.get("uInc"),
        }
        rows.append(row)

    return pd.DataFrame(rows)


# =======================================================================
# EXECUÇÃO PRINCIPAL
# =======================================================================
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta e salva Contas a Pagar EMPRESA A no Supabase")
    parser.add_argument("--no-full-refresh", action="store_false", dest="completo",
                        help="Busca só o período recente; insere/atualiza sem remover ausentes.")
    parser.add_argument("--lookback-days", type=int, default=365,
                        help="Janela de emissao em dias, usada só com --no-full-refresh (0 = tudo).")
    args = parser.parse_args(argv)

    filtros: Optional[Dict[str, Any]] = None
    if not args.completo and args.lookback_days > 0:
        de, ate = _date_window(args.lookback_days)
        filtros = {"filtrar_por_data_de": de, "filtrar_por_data_ate": ate}

    titulos = obter_todos_contas_pagar(filtros=filtros)
    print(f"Total de titulos coletados: {len(titulos)}")
    sincronizar(supabase_client, TABELA, expandir_contas_pagar(titulos), ID_CAMPO,
                remover_ausentes=args.completo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
