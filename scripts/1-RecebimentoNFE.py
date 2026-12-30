from __future__ import annotations

import os
from typing import Any, Dict, List, cast

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

# --- Parâmetros API ---
URL_BASE = "https://app.omie.com.br/api/v1/produtos/recebimentonfe/"

# --- Credenciais ---
APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")

# --- Supabase ---
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
TABELA = "recebimentos_nfe_empresa_a"
ID_CAMPO = "nidreceb"  # coluna lowercase no Supabase

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)

# --- Rede/paginação ---
REGISTROS_POR_PAGINA = int(os.getenv("OMIE_PAGE_SIZE", "500"))


def _as_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return cast(Dict[str, Any], value)
    return {}


def buscar_todos_recebimentos() -> List[Dict[str, Any]]:
    return coletar_paginas(
        URL_BASE, "ListarRecebimentos", APP_KEY, APP_SECRET, "recebimentos",
        campo_pagina="nPagina", campo_tamanho="nRegistrosPorPagina", tamanho=REGISTROS_POR_PAGINA,
    )


# ---------------------------------------------------------------------------
# Normalização para DataFrame
# ---------------------------------------------------------------------------

def _fmt_date(value) -> str | None:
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


def recebimentos_para_dataframe(recebimentos: List[Dict[str, Any]]) -> pd.DataFrame:
    """Normaliza os recebimentos em uma tabela plana (1 linha por recebimento)."""
    if not recebimentos:
        return pd.DataFrame()

    rows: List[Dict[str, Any]] = []

    for receb in recebimentos:
        cabec = _as_dict(receb.get("cabec"))
        info = _as_dict(receb.get("infoAdicionais"))
        totais = _as_dict(receb.get("totais"))
        transp = _as_dict(receb.get("transporte"))

        # parcelas pode vir como dict ou lista; normaliza como dict do primeiro item
        parcelas_raw = receb.get("parcelas")
        if isinstance(parcelas_raw, list):
            parcelas = _as_dict(parcelas_raw[0]) if parcelas_raw else {}
        else:
            parcelas = _as_dict(parcelas_raw)

        row: Dict[str, Any] = {
            # ID incremental
            ID_CAMPO: cabec.get("nIdReceb"),
            # cabec
            "cabec_cCNPJ_CPF": cabec.get("cCNPJ_CPF"),
            "cabec_cChaveNFe": cabec.get("cChaveNFe"),
            "cabec_cEtapa": cabec.get("cEtapa"),
            "cabec_cModeloNFe": cabec.get("cModeloNFe"),
            "cabec_cNome": cabec.get("cNome"),
            "cabec_cNumeroNFe": cabec.get("cNumeroNFe"),
            "cabec_cRazaoSocial": cabec.get("cRazaoSocial"),
            "cabec_cSerieNFe": cabec.get("cSerieNFe"),
            "cabec_dEmissaoNFe": _fmt_date(cabec.get("dEmissaoNFe")),
            "cabec_nIdFornecedor": cabec.get("nIdFornecedor"),
            "cabec_nValorNFe": cabec.get("nValorNFe"),
            # infoAdicionais
            "info_cCategCompra": info.get("cCategCompra"),
            "info_dRegistro": _fmt_date(info.get("dRegistro")),
            "info_nIdComprador": info.get("nIdComprador"),
            "info_nIdConta": info.get("nIdConta"),
            # parcelas
            "parcelas_cCodParcela": parcelas.get("cCodParcela"),
            "parcelas_nQtdParcela": parcelas.get("nQtdParcela"),
            # totais
            "totais_bcICMS": totais.get("bcICMS"),
            "totais_vICMS": totais.get("vICMS"),
            "totais_vTotalCOFINS": totais.get("vTotalCOFINS"),
            "totais_vTotalNFe": totais.get("vTotalNFe"),
            "totais_vTotalPIS": totais.get("vTotalPIS"),
            "totais_vTotalProdutos": totais.get("vTotalProdutos"),
            # transporte
            "transp_cCnpjCpfTransp": transp.get("cCnpjCpfTransp"),
            "transp_cEspecieVolume": transp.get("cEspecieVolume"),
            "transp_cNomeTransp": transp.get("cNomeTransp"),
            "transp_cRazaoTransp": transp.get("cRazaoTransp"),
            "transp_cTipoFrete": transp.get("cTipoFrete"),
            "transp_nIdTransportador": transp.get("nIdTransportador"),
            "transp_nPesoLiquido": transp.get("nPesoLiquido"),
            "transp_nQtdeVolume": transp.get("nQtdeVolume"),
        }

        rows.append(row)

    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    print("EXTRACAO DE RECEBIMENTOS DE NF-e - OMIE | Empresa: EMPRESA A")
    # Sempre lê tudo: o recebimento muda de etapa e valor depois de criado.
    recebimentos = buscar_todos_recebimentos()
    print(f"Total de recebimentos coletados: {len(recebimentos)}")
    sincronizar(supabase_client, TABELA, recebimentos_para_dataframe(recebimentos), ID_CAMPO)


if __name__ == "__main__":
    main()
