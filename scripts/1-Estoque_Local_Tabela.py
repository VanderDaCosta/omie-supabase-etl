import argparse
from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import ColetaIncompleta, coletar_paginas, sincronizar

# =======================================================================
# CONFIGURAÇÃO DOS PARÂMETROS DA API
# Documentação: https://developer.omie.com.br/service-list/
# =======================================================================
URL_PRODUTOS = "https://app.omie.com.br/api/v1/geral/produtos/"
URL_LOCAIS = "https://app.omie.com.br/api/v1/estoque/local/"
URL_ESTOQUE = "https://app.omie.com.br/api/v1/estoque/consulta/"

APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")
# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================


"""Indicação minha:
Este script foi mantido focado em 'posição de estoque por local' (snapshot atual).
Para reduzir volume de chamadas na API, ele NÃO lista produtos via ListarProdutos,
porque a própria chamada ListarPosEstoque já retorna os produtos existentes em cada local.

Se você precisa do cadastro completo de produtos, rode o script 1-Produtos_Tabela.py.
"""


def obter_todos_locais(n_reg_por_pagina: int = 500, pausa_s: float = 0.5) -> List[Dict[str, Any]]:
    locais = coletar_paginas(
        URL_LOCAIS, "ListarLocaisEstoque", APP_KEY, APP_SECRET, "locaisEncontrados",
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=n_reg_por_pagina,
        param_em_lista=False, pausa_s=pausa_s,
    )
    if not locais:
        raise ColetaIncompleta("Nenhum local de estoque encontrado.")
    return locais


def extrair_codigos_locais(locais: List[Dict[str, Any]]) -> List[int]:
    codigos: List[int] = []

    for item in locais:
        raw = item.get("codigo_local_estoque")
        if raw is None:
            continue
        try:
            codigos.append(int(raw))
        except Exception:
            continue

    # Remove duplicados preservando ordem
    codigos_unicos = list(dict.fromkeys(codigos))
    return codigos_unicos


def obter_estoque_de_um_local(
    codigo_local_estoque: int,
    n_reg_por_pagina: int = 500,
    pausa_s: float = 0.2,
) -> List[Dict[str, Any]]:
    itens = coletar_paginas(
        URL_ESTOQUE, "ListarPosEstoque", APP_KEY, APP_SECRET, "produtos",
        param={"codigo_local_estoque": codigo_local_estoque},
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=n_reg_por_pagina,
        param_em_lista=False, pausa_s=pausa_s, silencioso=True, conferir_total=False,
    )
    # Garante o campo do local no retorno (caso a API não traga em cada item)
    for item in itens:
        item.setdefault("codigo_local_estoque", codigo_local_estoque)
    return itens


def obter_estoque_por_locais(
    codigos_locais: List[int],
    n_reg_por_pagina: int = 500,
    pausa_s: float = 0.2,
) -> List[Dict[str, Any]]:
    todos: List[Dict[str, Any]] = []

    for idx, codigo in enumerate(codigos_locais, start=1):
        print(f"Estoque - consultando local {codigo} ({idx}/{len(codigos_locais)})...", end=" ")
        dados = obter_estoque_de_um_local(codigo, n_reg_por_pagina=n_reg_por_pagina, pausa_s=pausa_s)
        print(f"{len(dados)} registros.")
        todos.extend(dados)

    print(f"Total de registros de estoque (todos os locais): {len(todos)}")
    return todos


def _normalize_key(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, float):
        if pd.isna(value):
            return None
        if float(value).is_integer():
            return str(int(value))
        return str(value).strip() or None
    if isinstance(value, int):
        return str(value)
    s = str(value).strip()
    if not s:
        return None
    if s.endswith(".0"):
        try:
            return str(int(float(s)))
        except Exception:
            return s
    return s


def _choose_key_column(df: pd.DataFrame, candidates: List[str]) -> Optional[str]:
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _merge_incremental_df(
    df_atual: Optional[pd.DataFrame],
    df_novo: pd.DataFrame,
    key_cols: List[str],
) -> pd.DataFrame:
    if df_novo.empty:
        return df_novo

    df_novo = df_novo.copy()
    for c in key_cols:
        if c not in df_novo.columns:
            df_novo[c] = pd.NA

    df_novo["__row_key"] = df_novo[key_cols].apply(
        lambda row: "|".join((_normalize_key(v) or "") for v in row.tolist()), axis=1
    )
    df_novo = df_novo[df_novo["__row_key"] != "|" * (len(key_cols) - 1)]
    df_novo = df_novo.drop_duplicates(subset=["__row_key"])

    if df_atual is None or df_atual.empty:
        return df_novo.drop(columns=["__row_key"], errors="ignore")

    df_atual = df_atual.copy()
    for c in key_cols:
        if c not in df_atual.columns:
            df_atual[c] = pd.NA
    df_atual["__row_key"] = df_atual[key_cols].apply(
        lambda row: "|".join((_normalize_key(v) or "") for v in row.tolist()), axis=1
    )
    df_atual = df_atual[df_atual["__row_key"] != "|" * (len(key_cols) - 1)]
    df_atual = df_atual.drop_duplicates(subset=["__row_key"])

    for col in df_novo.columns:
        if col not in df_atual.columns:
            df_atual[col] = pd.NA

    atual_idx = df_atual.set_index("__row_key")
    novo_idx = df_novo.set_index("__row_key")

    common_cols = atual_idx.columns.intersection(novo_idx.columns)
    for col in common_cols:
        if pd.api.types.is_numeric_dtype(atual_idx[col]):
            ser = novo_idx[col]
            novo_idx[col] = pd.to_numeric(ser, errors="coerce")
        elif pd.api.types.is_string_dtype(atual_idx[col]):
            # Excel pode vir tipado como string. Se o novo tiver dict/list/número,
            # o update() quebra ao tentar atribuir em dtype string.
            ser2 = novo_idx[col]
            novo_idx[col] = ser2.map(
                lambda v: pd.NA
                if (v is None or v is pd.NA or (pd.api.types.is_scalar(v) and pd.isna(v)))
                else str(v)
            )

    atual_idx.update(novo_idx)
    novos_only = novo_idx.loc[~novo_idx.index.isin(atual_idx.index)]
    combinado = pd.concat([atual_idx, novos_only], axis=0)
    df_final = combinado.reset_index(drop=True)
    df_final = df_final.drop(columns=["__row_key"], errors="ignore")
    return df_final


# =======================================================================
# LÓGICA PRINCIPAL (SOMENTE REQUISIÇÃO + EXPORTAÇÃO BRUTA)
# =======================================================================

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta e salva Estoque por Local no Supabase (OMIE)")
    parser.add_argument("--request-delay-seconds", type=float, default=0.0,
                        help="Pausa entre páginas/requisições (padrão: 0).")
    args = parser.parse_args(argv)
    pausa = max(0.0, args.request_delay_seconds)

    print("Iniciando consulta de Estoque por Local na API OMIE...")
    codigos_locais = extrair_codigos_locais(obter_todos_locais(pausa_s=pausa))
    estoques = obter_estoque_por_locais(codigos_locais, pausa_s=pausa)
    sincronizar(supabase_client, "estoque_posicao", pd.DataFrame(estoques), "ncodprod,codigo_local_estoque")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
