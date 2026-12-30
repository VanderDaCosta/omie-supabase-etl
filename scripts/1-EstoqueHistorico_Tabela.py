import argparse
import math
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import ColetaIncompleta, coletar_paginas, datas_sem_dados, processar_por_data, sincronizar_data

# =======================================================================
# CONFIGURAÇÃO DOS PARÂMETROS DA API
# Documentação: https://developer.omie.com.br/service-list/
# =======================================================================
URL_LOCAIS = "https://app.omie.com.br/api/v1/estoque/local/"
URL_ESTOQUE = "https://app.omie.com.br/api/v1/estoque/consulta/"
URL_MOV_ESTOQUE = "https://app.omie.com.br/api/v1/estoque/movestoque/"

APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")
# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

TABELA_SUPABASE = "estoque_historico_mensal"
DATA_INICIO = date(2025, 1, 1)


def obter_todos_locais(n_reg_por_pagina: int = 500, pausa_s: float = 0.5) -> List[Dict[str, Any]]:
    locais = coletar_paginas(
        URL_LOCAIS, "ListarLocaisEstoque", APP_KEY, APP_SECRET, "locaisEncontrados",
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=n_reg_por_pagina,
        param_em_lista=False, pausa_s=pausa_s,
    )
    if not locais:
        raise ColetaIncompleta("Nenhum local de estoque encontrado.")
    return locais


def obter_estoque_de_um_local(
    codigo_local_estoque: int,
    n_reg_por_pagina: int = 500,
    pausa_s: float = 0.2,
    data_posicao: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """data_posicao: 'dd/MM/yyyy'. Se None, retorna a posição atual."""
    param: Dict[str, Any] = {"codigo_local_estoque": codigo_local_estoque}
    if data_posicao:
        param["dDataPosicao"] = data_posicao
    itens = coletar_paginas(
        URL_ESTOQUE, "ListarPosEstoque", APP_KEY, APP_SECRET, "produtos",
        param=param, campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=n_reg_por_pagina,
        param_em_lista=False, pausa_s=pausa_s, silencioso=True, conferir_total=False,
    )
    for item in itens:
        item.setdefault("codigo_local_estoque", codigo_local_estoque)
    return itens


def snapshot_todos_locais(
    codigos_locais: List[int],
    data_posicao: str,
    pausa_s: float = 0.3,
) -> List[Dict[str, Any]]:
    """Consulta posição de estoque para todos os locais em uma data específica."""
    todos: List[Dict[str, Any]] = []

    for idx, codigo in enumerate(codigos_locais, start=1):
        print(f"    [{idx}/{len(codigos_locais)}] local {codigo}...", end=" ")
        dados = obter_estoque_de_um_local(codigo, pausa_s=pausa_s, data_posicao=data_posicao)
        print(f"{len(dados)} itens.")
        todos.extend(dados)

    return todos


# =======================================================================
# PROCESSAMENTO POR DATA DE MOVIMENTO
# =======================================================================

def processar_data(
    data_ref: date,
    codigos_locais: List[int],
    nome_por_local: Dict[int, str],
    pausa_s: float = 0.3,
) -> pd.DataFrame:
    """
    Busca snapshot de posição de estoque para uma data específica em todos os locais.
    Retorna um DataFrame com uma linha por produto/local.

    Colunas geradas:
      data_referencia, ncodprod, ccodigo, cdescricao, codigo_local_estoque, nome_local,
      saldo, cmc, valor, estoque_minimo, fisico, npendente, nprecounitario, reservado
    """
    str_data = data_ref.strftime("%d/%m/%Y")
    print(f"  Snapshot ({str_data})...")
    registros = snapshot_todos_locais(codigos_locais, str_data, pausa_s=pausa_s)

    if not registros:
        return pd.DataFrame()

    df = pd.DataFrame(registros)
    df.columns = [c.lower() for c in df.columns]
    df = df.rename(columns={
        "nsaldo": "saldo",
        "ncmc": "cmc",
        "estoque_minimo": "estoque_minimo",
        "fisico": "fisico",
        "npendente": "npendente",
        "nprecounitario": "nprecounitario",
        "reservado": "reservado",
    })

    # Garante que todas as colunas numéricas existam e sejam float (não object),
    # coercionando valores não-numéricos (None, string vazia, etc.) para 0.
    # Isso corrige o caso em que a API OMIE retorna nsaldo/ncmc como None ou string
    # para datas históricas (dDataPosicao), que antes ficavam como NULL no Supabase.
    for col in ("saldo", "cmc", "estoque_minimo", "fisico", "npendente", "nprecounitario", "reservado"):
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0) if col in df.columns else 0.0

    # Se o saldo total for 0 após conversão, o OMIE não retornou dados de quantidade
    # para esta data (comportamento observado para datas de movimento administrativo,
    # ex: primeiro do mês. Retorna DataFrame vazio para não persistir zeros inválidos
    # no Supabase nem sobrescrever linhas com NULL que já existem.
    if df["saldo"].sum() == 0:
        print(f"  Aviso: saldo total = 0 para {str_data}. "
              "OMIE não retornou dados de quantidade — snapshot ignorado.")
        return pd.DataFrame()

    if "cdescricao" in df.columns:
        df["cdescricao"] = df["cdescricao"].fillna("")

    df["nome_local"] = df["codigo_local_estoque"].map(nome_por_local).fillna("")
    df["ncodprod"] = df["ncodprod"].apply(_to_id_str)
    df["codigo_local_estoque"] = df["codigo_local_estoque"].apply(_to_id_str)
    df["data_referencia"] = str(data_ref)
    df["valor"] = df["saldo"] * df["cmc"]

    COLUNAS_TABELA = [
        "data_referencia", "ncodprod", "codigo_local_estoque",
        "ccodigo", "cdescricao", "nome_local",
        "saldo", "cmc", "valor", "estoque_minimo",
        "fisico", "npendente", "nprecounitario", "reservado",
    ]
    return df[[c for c in COLUNAS_TABELA if c in df.columns]]


def _to_id_str(value: Any) -> str:
    """Converte IDs numéricos (int ou float) para string sem casas decimais."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    try:
        return str(int(float(value)))
    except (ValueError, TypeError):
        return str(value).strip()


# =======================================================================
# DETECÇÃO DE DATAS COM MOVIMENTOS  (ListarMovimentos)
# Retorna todas as datas individuais com movimentação de estoque,
# usadas para tirar um snapshot de posição por dia.
# =======================================================================

def obter_datas_com_movimentos(data_desde: date, data_ate: date, pausa_s: float = 0.5) -> Set[date]:
    """Datas do período [data_desde, data_ate] que tiveram movimentação de estoque."""
    produtos = coletar_paginas(
        URL_MOV_ESTOQUE, "ListarMovimentos", APP_KEY, APP_SECRET, "cadastros",
        param={"data_inicial": data_desde.strftime("%d/%m/%Y"), "data_final": data_ate.strftime("%d/%m/%Y")},
        pausa_s=pausa_s,
    )
    datas: Set[date] = set()
    for prod in produtos:
        for mov in (prod.get("movimentos") or []):
            if mov.get("dDataMovimento"):
                d = datetime.strptime(mov["dDataMovimento"], "%d/%m/%Y").date()
                if data_desde <= d <= data_ate:  # a API pode devolver fora do período
                    datas.add(d)
    return datas

# =======================================================================
# LÓGICA PRINCIPAL
# =======================================================================

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gera snapshots de posição de estoque nas datas com movimento e salva no Supabase."
    )
    parser.add_argument("--lookback-days", type=int, default=15,
                        help="Refaz os últimos N dias, além das datas que faltam na tabela (padrão: 15).")
    parser.add_argument("--full-refresh", action="store_true",
                        help="Refaz todas as datas do período (demorado).")
    parser.add_argument("--request-delay-seconds", type=float, default=0.3,
                        help="Pausa entre requisições em segundos (padrão: 0.3).")
    args = parser.parse_args(argv)
    pausa = max(0.0, args.request_delay_seconds)
    hoje = date.today()

    nome_por_local: Dict[int, str] = {}
    for item in obter_todos_locais(pausa_s=pausa):
        if item.get("codigo_local_estoque") is not None:
            codigo = int(item["codigo_local_estoque"])
            nome_por_local.setdefault(codigo, item.get("descricao", str(codigo)))
    codigos_locais: List[int] = list(nome_por_local)

    datas = sorted(obter_datas_com_movimentos(DATA_INICIO, hoje, pausa_s=pausa) | {hoje})
    inicio_janela = hoje - timedelta(days=max(0, args.lookback_days))
    novas = set(datas_sem_dados(supabase_client, TABELA_SUPABASE, "data_referencia", datas))
    fazer = [d for d in datas if args.full_refresh or d >= inicio_janela or d in novas]
    print(f"Histórico de estoque: {len(fazer)} de {len(datas)} datas a processar ({len(novas)} sem dados).")

    def processar(d: date) -> None:
        df = processar_data(d, codigos_locais, nome_por_local, pausa_s=pausa)
        if df.empty:
            print(f"  Sem dados para {d}; mantido o que já existe.")
            return
        sincronizar_data(supabase_client, TABELA_SUPABASE, df, "data_referencia,ncodprod,codigo_local_estoque",
                         {"data_referencia": d.isoformat()}, d in novas)

    return processar_por_data(fazer, processar)


if __name__ == "__main__":
    raise SystemExit(main())
