from typing import Any, Dict, List

from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

import pandas as pd

# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/geral/vendedores/"

APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")
# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

TABELA_SUPABASE = "vendedores"
ID_CAMPO = "codigo"


# =======================================================================
# FUNÇÃO PARA EXPANDIR / SELECIONAR COLUNAS
# =======================================================================

def expandir_vendedores(vendedores: List[Dict[str, Any]]) -> pd.DataFrame:
    """Equivalente ao Table.FromList + ExpandRecordColumn do Power Query."""

    if not vendedores:
        return pd.DataFrame()

    df = pd.DataFrame(vendedores)

    colunas_origem = ["codigo", "nome", "email", "fatura_pedido", "comissao"]

    for col in colunas_origem:
        if col not in df.columns:
            df[col] = None

    df = df[colunas_origem]
    return df


# =======================================================================
# LÓGICA PRINCIPAL
# =======================================================================

def main() -> None:
    print("Iniciando busca de Vendedores na API OMIE...")
    vendedores = coletar_paginas(
        URL_BASE, "ListarVendedores", APP_KEY, APP_SECRET, "cadastro",
        param={"apenas_importado_api": "N"}, tamanho=100, param_em_lista=False,
    )
    print(f"Total de vendedores coletados: {len(vendedores)}")
    sincronizar(supabase_client, TABELA_SUPABASE, expandir_vendedores(vendedores), ID_CAMPO)


if __name__ == "__main__":
    main()
