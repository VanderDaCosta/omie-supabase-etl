from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, cast

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, garantir_ids_unicos, sincronizar

# --- Parâmetros API ---
URL_BASE = "https://app.omie.com.br/api/v1/financas/mf/"

# --- Credenciais ---
APP_KEY = obrigatoria("OMIE_APP_KEY_EMPRESA_B")
APP_SECRET = obrigatoria("OMIE_APP_SECRET_EMPRESA_B")

# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

# --- Configurações ---
ID_CAMPO = "mf_id"
TABELA_SUPABASE = "movimentos_financeiros_empresa_b"

# --- Rede/paginação ---
REGISTROS_POR_PAGINA = int(os.getenv("OMIE_MF_PAGE_SIZE", "500"))


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return cast(Dict[str, Any], value)
    return {}


def _as_list(value: Any) -> List[Any]:
    if isinstance(value, list):
        return cast(List[Any], value)
    return []


def _mf_id_from_mov(mov: Dict[str, Any]) -> str:
    det = _as_dict(mov.get("detalhes"))

    for key in ("nCodBaixa", "nCodMovCC", "nCodTitulo"):
        val = det.get(key)
        if val is not None and str(val).strip() != "":
            return f"{key}:{val}"

    resumo = _as_dict(mov.get("resumo"))
    parts = [
        str(det.get("dDtPagamento") or ""),
        str(det.get("cStatus") or ""),
        str(det.get("cCodCateg") or ""),
        str(resumo.get("nValPago") or ""),
    ]
    return "FALLBACK:" + "|".join(parts)


def buscar_todos_movimentos() -> List[Dict[str, Any]]:
    return coletar_paginas(
        URL_BASE, "ListarMovimentos", APP_KEY, APP_SECRET, "movimentos",
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=REGISTROS_POR_PAGINA,
    )


def _fmt_date(value: Any) -> Optional[str]:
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


def movimentos_para_dataframe(movimentos: List[Dict[str, Any]]) -> pd.DataFrame:
    if not movimentos:
        return pd.DataFrame()

    rows: List[Dict[str, Any]] = []

    for mov in movimentos:
        det = _as_dict(mov.get("detalhes"))
        res = _as_dict(mov.get("resumo"))

        base_row: Dict[str, Any] = {
            ID_CAMPO: _mf_id_from_mov(mov),
            "detalhes_dDtPagamento": _fmt_date(det.get("dDtPagamento")),
            "detalhes_dDtVenc": _fmt_date(det.get("dDtVenc")),
            "detalhes_dDtPrevisao": _fmt_date(det.get("dDtPrevisao")),
            "detalhes_dDtEmissao": _fmt_date(det.get("dDtEmissao")),
            "detalhes_dDtRegistro": _fmt_date(det.get("dDtRegistro")),
            "detalhes_cStatus": det.get("cStatus"),
            "detalhes_cNatureza": det.get("cNatureza"),
            "detalhes_cCodCateg": det.get("cCodCateg"),
            "detalhes_cGrupo": det.get("cGrupo"),
            "detalhes_nCodCC": det.get("nCodCC"),
            "detalhes_nCodTitulo": det.get("nCodTitulo"),
            "detalhes_nCodBaixa": det.get("nCodBaixa"),
            "detalhes_nCodMovCC": det.get("nCodMovCC"),
            "detalhes_cOperacao": det.get("cOperacao"),
            "detalhes_nValorTitulo": det.get("nValorTitulo"),
            "resumo_cLiquidado": res.get("cLiquidado"),
            "resumo_nValPago": res.get("nValPago"),
            "resumo_nValLiquido": res.get("nValLiquido"),
            "resumo_nDesconto": res.get("nDesconto"),
            "resumo_nJuros": res.get("nJuros"),
            "resumo_nMulta": res.get("nMulta"),
            "resumo_nValAberto": res.get("nValAberto"),
        }

        categorias = _as_list(mov.get("categorias"))
        if not categorias:
            rows.append(base_row)
            continue

        for cat in categorias:
            cat = _as_dict(cat)
            row: Dict[str, Any] = dict(base_row)
            row["cat_cCodCateg"] = cat.get("cCodCateg")
            row["cat_nDistrPercentual"] = cat.get("nDistrPercentual")
            row["cat_nDistrValor"] = cat.get("nDistrValor")
            row["cat_nValorFixo"] = cat.get("nValorFixo")
            rows.append(row)

    # Sem isso, as linhas de um movimento rateado teriam o mesmo ID e uma apagaria a outra.
    return pd.DataFrame(garantir_ids_unicos(rows, ID_CAMPO, "cat_cCodCateg"))


def main() -> None:
    print("EXTRACAO DE MOVIMENTOS FINANCEIROS (MF) - OMIE | Empresa: EMPRESA B")
    movimentos = buscar_todos_movimentos()
    df = movimentos_para_dataframe(movimentos)
    print(f"{len(movimentos)} movimentos coletados, {len(df)} linhas (1 por categoria).")
    sincronizar(supabase_client, TABELA_SUPABASE, df, ID_CAMPO)


if __name__ == "__main__":
    main()
