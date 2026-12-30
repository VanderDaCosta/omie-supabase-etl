from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, List, Optional, cast

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

# --- Parâmetros API ---
URL_BASE = "https://app.omie.com.br/api/v1/financas/contacorrentelancamentos/"

# --- Credenciais OMIE (EMPRESA B) ---
APP_KEY = obrigatoria("OMIE_APP_KEY_EMPRESA_B")
APP_SECRET = obrigatoria("OMIE_APP_SECRET_EMPRESA_B")

# --- Credenciais Supabase ---
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)

TABELA_SUPABASE = "mov_contas_correntes_empresa_b"
ID_CAMPO = "ncodlanc"

# --- Rede/paginação ---
REGISTROS_POR_PAGINA = int(os.getenv("OMIE_CC_PAGE_SIZE", "500"))


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return cast(Dict[str, Any], value)
    return {}


def _to_int(value: Any) -> Optional[int]:
    """Converte float do pandas para int. Retorna None se nulo ou inválido."""
    if value is None:
        return None
    try:
        f = float(value)
        if math.isnan(f):
            return None
        return int(f)
    except (TypeError, ValueError):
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


def buscar_todos_lancamentos() -> List[Dict[str, Any]]:
    return coletar_paginas(
        URL_BASE, "ListarLancCC", APP_KEY, APP_SECRET, "listaLancamentos",
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=REGISTROS_POR_PAGINA,
    )


def lancamentos_para_dataframe(lancamentos: List[Dict[str, Any]]) -> pd.DataFrame:
    if not lancamentos:
        return pd.DataFrame()

    rows: List[Dict[str, Any]] = []
    for lanc in lancamentos:
        cab = _as_dict(lanc.get("cabecalho"))
        det = _as_dict(lanc.get("detalhes"))
        div = _as_dict(lanc.get("diversos"))
        info = _as_dict(lanc.get("info"))
        transf = _as_dict(lanc.get("transferencia"))

        a_cod_categ = det.get("aCodCateg")

        row: Dict[str, Any] = {
            "cCodIntLanc": lanc.get("cCodIntLanc"),
            "cabecalho_dDtLanc": _fmt_date(cab.get("dDtLanc")),
            "cabecalho_nCodCC": _to_int(cab.get("nCodCC")),
            "cabecalho_nValorLanc": cab.get("nValorLanc"),
            "detalhes_aCodCateg": json.dumps(a_cod_categ) if a_cod_categ is not None else None,
            "detalhes_cCodCateg": det.get("cCodCateg"),
            "detalhes_cNumDoc": det.get("cNumDoc"),
            "detalhes_cObs": det.get("cObs"),
            "detalhes_cTipo": det.get("cTipo"),
            "detalhes_nCodCliente": _to_int(det.get("nCodCliente")),
            "detalhes_nCodProjeto": _to_int(det.get("nCodProjeto")),
            "diversos_cHrConc": div.get("cHrConc"),
            "diversos_cIdentLanc": div.get("cIdentLanc"),
            "diversos_cNatureza": div.get("cNatureza"),
            "diversos_cOrigem": div.get("cOrigem"),
            "diversos_cUsConc": div.get("cUsConc"),
            "diversos_dDtConc": _fmt_date(div.get("dDtConc")),
            "diversos_nCodComprador": _to_int(div.get("nCodComprador")),
            "diversos_nCodLancCP": _to_int(div.get("nCodLancCP")),
            "diversos_nCodVendedor": _to_int(div.get("nCodVendedor")),
            "info_cImpAPI": info.get("cImpAPI"),
            "info_dAlt": _fmt_date(info.get("dAlt")),
            "info_dInc": _fmt_date(info.get("dInc")),
            "info_hAlt": info.get("hAlt"),
            "info_hInc": info.get("hInc"),
            "info_uAlt": info.get("uAlt"),
            "info_uInc": info.get("uInc"),
            "nCodAgrup": _to_int(lanc.get("nCodAgrup")),
            "nCodLanc": _to_int(lanc.get("nCodLanc")),
            "transferencia_nCodCCDestino": _to_int(transf.get("nCodCCDestino")),
        }
        rows.append(row)

    return pd.DataFrame(rows)


def main() -> None:
    print("EXTRACAO DE LANCAMENTOS DE CONTAS CORRENTES - OMIE | Empresa: EMPRESA B")
    lancamentos = buscar_todos_lancamentos()
    print(f"Total de lancamentos coletados: {len(lancamentos)}")
    sincronizar(supabase_client, TABELA_SUPABASE, lancamentos_para_dataframe(lancamentos), ID_CAMPO)


if __name__ == "__main__":
    main()
