import argparse
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar


# =======================================================================
# CREDENCIAIS SUPABASE
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)
# =======================================================================

# =======================================================================
# CONFIGURAÇÃO DOS PARÂMETROS DA API
# Documentação: https://developer.omie.com.br/service-list/
# Serviço: Geral > Clientes
# Endpoint: /api/v1/geral/clientes/
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/geral/clientes/"

APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")

def _ddmmyyyy(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _date_window_omie_ddmmyyyy(lookback_days: int) -> tuple[str, str]:
    lb = max(0, int(lookback_days))
    hoje = date.today()
    inicio = hoje - timedelta(days=lb)
    return _ddmmyyyy(inicio), _ddmmyyyy(hoje)


# =======================================================================
# FUNÇÃO PARA EXPANDIR/CORRIGIR COLUNAS NO PADRÃO DO POWER QUERY
# =======================================================================

def expandir_clientes(clientes: List[Dict[str, Any]]) -> pd.DataFrame:
    """Converte a lista de clientes para DataFrame e seleciona/renomeia colunas.

    Essa etapa equivale ao Table.FromList + ExpandRecordColumn do Power Query.
    """

    if not clientes:
        return pd.DataFrame()

    df = pd.DataFrame(clientes)

    # Colunas usadas no M + nomes finais definidos no script M
    colunas_origem = [
        "codigo_cliente_omie",
        "codigo_cliente_integracao",
        "razao_social",
        "nome_fantasia",
        "cnpj_cpf",
        "endereco",
        "bairro",
        "cidade",
        "estado",
        "cep",
        "telefone1_ddd",
        "telefone1_numero",
        "email",
        "inativo",
    ]

    # Garante que as colunas existam, mesmo que a API não retorne alguma.
    for col in colunas_origem:
        if col not in df.columns:
            df[col] = None

    df = df[colunas_origem]

    return df


# =======================================================================
# LÓGICA PRINCIPAL
# =======================================================================

def coletar_clientes(filtros: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return coletar_paginas(
        URL_BASE, "ListarClientes", APP_KEY, APP_SECRET, "clientes_cadastro",
        param=filtros, param_em_lista=False,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta e salva Clientes no Supabase (OMIE)")
    parser.add_argument("--no-full-refresh", action="store_false", dest="completo",
                        help="Busca só o período recente; insere/atualiza sem remover ausentes.")
    parser.add_argument("--lookback-days", type=int, default=7,
                        help="Janela em dias, usada só com --no-full-refresh (0 = tudo).")
    args = parser.parse_args(argv)

    print("Iniciando busca de Clientes na API OMIE...")
    if args.completo or args.lookback_days <= 0:
        clientes = coletar_clientes()
    else:
        de, ate = _date_window_omie_ddmmyyyy(args.lookback_days)
        periodo = {"filtrar_por_data_de": de, "filtrar_por_data_ate": ate}
        clientes = coletar_clientes({**periodo, "filtrar_apenas_inclusao": "S"})
        clientes += coletar_clientes({**periodo, "filtrar_apenas_alteracao": "S"})

    print(f"Total de clientes coletados: {len(clientes)}")
    sincronizar(supabase_client, "clientes", expandir_clientes(clientes), "codigo_cliente_omie",
                remover_ausentes=args.completo, manter_vazio=True)
    return 0


# =======================================================================
# EXECUÇÃO
# =======================================================================

if __name__ == "__main__":
    raise SystemExit(main())
