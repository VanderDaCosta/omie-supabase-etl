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
# PARÂMETROS DE ACESSO
# =======================================================================
APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")

URL_BASE = "https://app.omie.com.br/api/v1/geral/produtos/"


def _ddmmyyyy(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _date_window_omie_ddmmyyyy(lookback_days: int) -> tuple[str, str]:
    lb = max(0, int(lookback_days))
    hoje = date.today()
    inicio = hoje - timedelta(days=lb)
    return _ddmmyyyy(inicio), _ddmmyyyy(hoje)

# =======================================================================
# FUNÇÃO PARA BUSCAR DADOS (COM PAGINAÇÃO)
# =======================================================================
def obter_todos_os_produtos(filtros: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Busca todos os produtos da API OMIE (100 por página é o máximo deste serviço)."""
    return coletar_paginas(
        URL_BASE, "ListarProdutos", APP_KEY, APP_SECRET, "produto_servico_cadastro",
        param={"filtrar_apenas_omiepdv": "N", **(filtros or {})},
        tamanho=100, param_em_lista=False,
    )


# =======================================================================
# LÓGICA PRINCIPAL - Executa a coleta e transformação
# =======================================================================
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta e salva Produtos no Supabase (OMIE)")
    parser.add_argument("--no-full-refresh", action="store_false", dest="completo",
                        help="Busca só o período recente; insere/atualiza sem remover ausentes.")
    parser.add_argument("--lookback-days", type=int, default=7,
                        help="Janela em dias, usada só com --no-full-refresh (0 = tudo).")
    args = parser.parse_args(argv)

    print("Iniciando busca de Produtos na API OMIE...")
    if args.completo or args.lookback_days <= 0:
        produtos = obter_todos_os_produtos()
    else:
        de, ate = _date_window_omie_ddmmyyyy(args.lookback_days)
        periodo = {"filtrar_por_data_de": de, "filtrar_por_data_ate": ate}
        produtos = obter_todos_os_produtos({**periodo, "filtrar_apenas_inclusao": "S"})
        produtos += obter_todos_os_produtos({**periodo, "filtrar_apenas_alteracao": "S"})

    print(f"Total de produtos coletados: {len(produtos)}")
    sincronizar(supabase_client, "produtos", pd.DataFrame(produtos), "codigo_produto",
                remover_ausentes=args.completo)
    return 0


# =======================================================================
# EXECUÇÃO
# =======================================================================
if __name__ == "__main__":
    raise SystemExit(main())
