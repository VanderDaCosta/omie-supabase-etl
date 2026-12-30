import argparse
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, datas_sem_dados, processar_por_data, sincronizar_data

URL_ESTOQUE = "https://app.omie.com.br/api/v1/estoque/consulta/"

############# credenciais OMIE
APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

TABELA_SUPABASE = "estoque_posicao_auditoria"
# Chave composta para upsert
ON_CONFLICT = "codigo_produto,codigo_local_estoque,data_posicao"

# =======================================================================
# data incial da consulta
DATA_INICIO = "01/08/2026"
# =======================================================================

# Mapeamento dos campos crus retornados pelo OMIE -> colunas da tabela Supabase
COLUNAS_MAP: Dict[str, str] = {
    "nCodProd": "codigo_produto",
    "cCodInt": "codigo_integracao",
    "cCodigo": "codigo_sku",
    "cDescricao": "descricao",
    "nPrecoUnitario": "preco_unitario",
    "nSaldo": "saldo",
    "nCMC": "custo_medio_contabil",
    "nPendente": "qtde_pendente",
    "estoque_minimo": "estoque_minimo",
    "codigo_local_estoque": "codigo_local_estoque",
    "reservado": "qtde_reservada",
    "fisico": "qtde_fisica",
}

COL_DATA = "data_posicao"
COL_MES = "mes_referencia"


def _ddmmyyyy(dt: date) -> str:
    return dt.strftime("%d/%m/%Y")


def _to_iso(ddmmyyyy: str) -> str:
    """Converte DD/MM/YYYY para YYYY-MM-DD (ISO 8601)."""
    d, m, y = ddmmyyyy.split("/")
    return f"{y}-{m.zfill(2)}-{d.zfill(2)}"


def _daterange(inicio: date, fim: date):
    dia = inicio
    while dia <= fim:
        yield dia
        dia += timedelta(days=1)


def parse_data_inicio(data_str: str) -> date:
    """Recebe 'DD/MM/AAAA' e retorna a data correspondente."""
    try:
        return datetime.strptime(data_str.strip(), "%d/%m/%Y").date()
    except (ValueError, AttributeError):
        raise ValueError(f"Data inválida: '{data_str}'. Use o formato DD/MM/AAAA, ex.: 01/01/2026.")


def obter_posicao_do_dia(data_posicao: str, n_reg_por_pagina: int = 500, pausa_s: float = 0.3) -> List[Dict[str, Any]]:
    itens = coletar_paginas(
        URL_ESTOQUE, "ListarPosEstoque", APP_KEY, APP_SECRET, "produtos",
        param={"dDataPosicao": data_posicao, "cExibeTodos": "S", "codigo_local_estoque": "TODOS"},
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", tamanho=n_reg_por_pagina,
        param_em_lista=False, pausa_s=pausa_s, silencioso=True, conferir_total=False,
    )
    for item in itens:
        item["data_posicao"] = data_posicao
    return itens


# =======================================================================
# TRANSFORMAÇÃO PARA O FORMATO DA TABELA SUPABASE
# =======================================================================

def expandir_posicao(registros: List[Dict[str, Any]]) -> pd.DataFrame:
    if not registros:
        return pd.DataFrame()

    linhas: List[Dict[str, Any]] = []
    for item in registros:
        linha = {nome: item.get(campo) for campo, nome in COLUNAS_MAP.items()}
        data_iso = _to_iso(item.get("data_posicao", ""))
        linha[COL_DATA] = data_iso
        linha[COL_MES] = data_iso[:7]  # 'AAAA-MM' extraído da própria data
        linhas.append(linha)

    df = pd.DataFrame(linhas)

    for col in ("saldo", "custo_medio_contabil", "preco_unitario", "qtde_pendente",
                "estoque_minimo", "qtde_reservada", "qtde_fisica"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    df["valor"] = df["saldo"] * df["custo_medio_contabil"]
    return df


# =======================================================================
# LÓGICA PRINCIPAL (AUDITORIA DESDE DATA_INICIO ATÉ HOJE)
# =======================================================================

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Auditoria - Posicao de Estoque dia a dia desde uma data ate hoje (OMIE) -> Supabase"
    )
    parser.add_argument("--data-inicio", default=DATA_INICIO,
                        help="Data inicial, formato DD/MM/AAAA (padrão: DATA_INICIO no topo do arquivo).")
    parser.add_argument("--lookback-days", type=int, default=15,
                        help="Refaz os últimos N dias, além das datas que faltam na tabela (padrão: 15).")
    parser.add_argument("--full-refresh", action="store_true",
                        help="Refaz todas as datas do período (demorado).")
    parser.add_argument("--reg-por-pagina", type=int, default=500)
    parser.add_argument("--request-delay-seconds", type=float, default=0.3)
    args = parser.parse_args(argv)

    dt_inicio = parse_data_inicio(args.data_inicio)
    if dt_inicio > date.today():
        raise ValueError(f"data-inicio ({args.data_inicio}) não pode ser posterior a hoje.")

    datas = list(_daterange(dt_inicio, date.today()))
    inicio_janela = date.today() - timedelta(days=max(0, args.lookback_days))
    novas = set(datas_sem_dados(supabase_client, TABELA_SUPABASE, COL_DATA, datas))
    fazer = [d for d in datas if args.full_refresh or d >= inicio_janela or d in novas]
    print(f"Auditoria de estoque: {len(fazer)} de {len(datas)} datas a processar ({len(novas)} sem dados).")
    pausa = max(0.0, args.request_delay_seconds)

    def processar(d: date) -> None:
        df = expandir_posicao(obter_posicao_do_dia(_ddmmyyyy(d), args.reg_por_pagina, pausa))
        sincronizar_data(supabase_client, TABELA_SUPABASE, df, ON_CONFLICT, {COL_DATA: d.isoformat()}, d in novas)
        time.sleep(pausa)

    return processar_por_data(fazer, processar)


if __name__ == "__main__":
    raise SystemExit(main())
