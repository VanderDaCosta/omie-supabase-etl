import argparse
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, datas_sem_dados, processar_por_data, sincronizar_data

# =======================================================================
# CONFIGURAÇÃO DA API E EMPRESAS
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/estoque/consulta/"

EMPRESAS = [
    {
        "nome": "Empresa A",
        "app_key": obrigatoria("OMIE_APP_KEY"),
        "app_secret": obrigatoria("OMIE_APP_SECRET"),
    },
]

DATA_INICIO_DEFAULT = date(2025, 1, 1)

# =======================================================================
# CONFIGURAÇÃO DO SUPABASE
# =======================================================================
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)

TABELA_SUPABASE = "posicao_estoque"
# Chave composta para upsert — deve ter UNIQUE CONSTRAINT na tabela do Supabase
ON_CONFLICT = "empresa,codigo_produto,codigo_local_estoque,data_posicao"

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
COL_EMPRESA = "empresa"

# =======================================================================
# HELPERS DE DATA
# =======================================================================
def _ddmmyyyy(d: date) -> str:
    return d.strftime("%d/%m/%Y")

def _parse_ddmmyyyy(s: str) -> date:
    return date(int(s[6:]), int(s[3:5]), int(s[:2]))

def _to_iso(ddmmyyyy: str) -> str:
    """Converte DD/MM/YYYY para YYYY-MM-DD (ISO 8601)."""
    d, m, y = ddmmyyyy.split("/")
    return f"{y}-{m.zfill(2)}-{d.zfill(2)}"

def _gerar_datas(inicio: date, fim: date):
    d = inicio
    while d <= fim:
        yield d
        d += timedelta(days=1)


def coletar_posicao_data(data_posicao: str, app_key: str, app_secret: str, codigo_local_estoque: int = 0, exibe_todos: str = "N") -> List[Dict[str, Any]]:
    itens = coletar_paginas(
        URL_BASE, "ListarPosEstoque", app_key, app_secret, "produtos",
        param={
            "dDataPosicao": data_posicao,
            "cExibeTodos": exibe_todos,
            "codigo_local_estoque": codigo_local_estoque,
        },
        campo_pagina="nPagina", campo_tamanho="nRegPorPagina", pausa_s=0.1, silencioso=True, conferir_total=False,
    )
    for item in itens:
        item.setdefault("codigo_local_estoque", codigo_local_estoque)
    return itens

def expandir_posicao(registros: List[Dict[str, Any]], data_posicao_iso: str, nome_empresa: str) -> pd.DataFrame:
    if not registros:
        return pd.DataFrame()
    linhas: List[Dict[str, Any]] = []
    for item in registros:
        linha = {nome: item.get(campo) for campo, nome in COLUNAS_MAP.items()}
        linha[COL_DATA] = data_posicao_iso
        linha[COL_EMPRESA] = nome_empresa
        linhas.append(linha)
    return pd.DataFrame(linhas)


# =======================================================================
# EXECUÇÃO PRINCIPAL
# =======================================================================
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta Posição de Estoque Multi-Empresas → Supabase")
    parser.add_argument("--data-inicio", default=_ddmmyyyy(DATA_INICIO_DEFAULT))
    parser.add_argument("--data-fim", default=None)
    parser.add_argument("--lookback-days", type=int, default=15,
                        help="Refaz os últimos N dias, além das datas que faltam na tabela (padrão: 15).")
    parser.add_argument("--full-refresh", action="store_true",
                        help="Refaz todas as datas do período (demorado).")
    parser.add_argument("--codigo-local", type=int, default=0)
    parser.add_argument("--exibe-todos", choices=["S", "N"], default="N")
    parser.add_argument("--delay-entre-datas", type=float, default=0.5)
    args = parser.parse_args(argv)

    data_fim = _parse_ddmmyyyy(args.data_fim) if args.data_fim else date.today()
    datas = list(_gerar_datas(_parse_ddmmyyyy(args.data_inicio), data_fim))
    inicio_janela = date.today() - timedelta(days=max(0, args.lookback_days))

    retorno = 0
    for empresa in EMPRESAS:
        nome = empresa["nome"]
        novas = set(datas_sem_dados(supabase_client, TABELA_SUPABASE, COL_DATA, datas, {COL_EMPRESA: nome}))
        fazer = [d for d in datas if args.full_refresh or d >= inicio_janela or d in novas]
        print(f"--- {nome}: {len(fazer)} de {len(datas)} datas a processar ({len(novas)} sem dados) ---")

        def processar(d: date) -> None:
            itens = coletar_posicao_data(
                _ddmmyyyy(d), empresa["app_key"], empresa["app_secret"], args.codigo_local, args.exibe_todos,
            )
            df = expandir_posicao(itens, d.isoformat(), nome)
            sincronizar_data(supabase_client, TABELA_SUPABASE, df, ON_CONFLICT,
                             {COL_EMPRESA: nome, COL_DATA: d.isoformat()}, d in novas)
            time.sleep(args.delay_entre_datas)

        retorno = max(retorno, processar_por_data(fazer, processar))
    return retorno

if __name__ == "__main__":
    raise SystemExit(main())
