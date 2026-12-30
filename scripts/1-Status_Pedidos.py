import argparse
import json
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd
from supabase import create_client

from config import obrigatoria
from comum import coletar_paginas, sincronizar

# =======================================================================
# CONFIGURAÇÃO DA API
# =======================================================================
URL_BASE = "https://app.omie.com.br/api/v1/produtos/pedido/"
APP_KEY = obrigatoria("OMIE_APP_KEY")
APP_SECRET = obrigatoria("OMIE_APP_SECRET")

# =======================================================================
# CONFIGURAÇÃO DO SUPABASE
# =======================================================================
SUPABASE_URL = obrigatoria("SUPABASE_URL")
SUPABASE_KEY = obrigatoria("SUPABASE_KEY")
TABELA = "status_pedidos"
ID_CAMPO = "codigo_pedido"

supabase_client = create_client(SUPABASE_URL, SUPABASE_KEY)

# Colunas que contêm estruturas (dict/list) → serializar como JSON texto
COLUNAS_JSON = [
    "departamentos", "det", "exportacao", "frete",
    "informacoes_adicionais", "lista_parcelas", "observacoes",
]


# =======================================================================
# EXPANSÃO DOS DADOS (SEM NENHUM TIPO DE TIPAGEM)
# =======================================================================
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


def expandir_pedidos(pedidos: List[Dict[str, Any]]) -> pd.DataFrame:
    registros: List[Dict[str, Any]] = []

    for pedido in pedidos:
        cab = pedido.get("cabecalho", {})
        info = pedido.get("infoCadastro", {})
        total = pedido.get("total_pedido", {})
        frete = pedido.get("frete", {})

        registro: Dict[str, Any] = {
            # --- COLUNAS "Column1 Expandido" (mantidas como JSON para exportação) ---
            # No seu M essas colunas existem antes de serem removidas depois.
            "departamentos": pedido.get("departamentos"),
            "det": pedido.get("det"),
            "exportacao": pedido.get("exportacao"),
            "frete": pedido.get("frete"),
            "informacoes_adicionais": pedido.get("informacoes_adicionais"),
            "lista_parcelas": pedido.get("lista_parcelas"),
            "observacoes": pedido.get("observacoes"),

            # --- CABECALHO ("cabecalho Expandido1") ---
            "bloqueado": cab.get("bloqueado"),
            "codigo_cenario_impostos": cab.get("codigo_cenario_impostos"),
            "codigo_cliente": cab.get("codigo_cliente"),
            "codigo_empresa": cab.get("codigo_empresa"),
            "codigo_parcela": cab.get("codigo_parcela"),
            "codigo_pedido": cab.get("codigo_pedido"),
            "codigo_pedido_integracao": cab.get("codigo_pedido_integracao"),
            "data_previsao": _fmt_date(cab.get("data_previsao")),
            "enc_data": _fmt_date(cab.get("enc_data")),
            "enc_hora": cab.get("enc_hora"),
            "enc_motivo": cab.get("enc_motivo"),
            "enc_user": cab.get("enc_user"),
            "encerrado": cab.get("encerrado"),
            "etapa": cab.get("etapa"),
            "importado_api": cab.get("importado_api"),
            "numero_pedido": cab.get("numero_pedido"),
            "origem_pedido": cab.get("origem_pedido"),
            "qtde_parcelas": cab.get("qtde_parcelas"),
            "quantidade_itens": cab.get("quantidade_itens"),

            # --- INFO CADASTRO ("infoCadastro Expandido1") ---
            "autorizado": info.get("autorizado"),
            "cancelado": info.get("cancelado"),
            "denegado": info.get("denegado"),
            "devolvido": info.get("devolvido"),
            "devolvido_parcial": info.get("devolvido_parcial"),
            "faturado": info.get("faturado"),

            # --- TOTAL PEDIDO ("total_pedido Expandido") ---
            "base_calculo_icms": total.get("base_calculo_icms"),
            "base_calculo_st": total.get("base_calculo_st"),
            "valor_IPI": total.get("valor_IPI"),
            "valor_cofins": total.get("valor_cofins"),
            "valor_csll": total.get("valor_csll"),
            "valor_deducoes": total.get("valor_deducoes"),
            "valor_descontos": total.get("valor_descontos"),
            "valor_icms": total.get("valor_icms"),
            "valor_inss": total.get("valor_inss"),
            "valor_ir": total.get("valor_ir"),
            "valor_iss": total.get("valor_iss"),
            "valor_mercadorias": total.get("valor_mercadorias"),
            "valor_pis": total.get("valor_pis"),
            "valor_st": total.get("valor_st"),
            "valor_total_pedido": total.get("valor_total_pedido"),

            # --- FRETE ---
            "numero_lacre": frete.get("numero_lacre"),
        }

        registros.append(registro)

    df = pd.DataFrame(registros)

    return df


def salvar_no_supabase(df: pd.DataFrame, remover_ausentes: bool) -> None:
    for col in COLUNAS_JSON:
        if col in df.columns:
            df[col] = df[col].apply(
                lambda v: json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else None
            )
    sincronizar(supabase_client, TABELA, df, ID_CAMPO, remover_ausentes=remover_ausentes)


def coletar_pedidos(filtros: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return coletar_paginas(
        URL_BASE, "ListarPedidos", APP_KEY, APP_SECRET, "pedido_venda_produto",
        param=filtros, tamanho=100, param_em_lista=False,
    )

# =======================================================================
# EXECUÇÃO PRINCIPAL
# =======================================================================
def main() -> int:
    parser = argparse.ArgumentParser(description="Coleta pedidos de venda do OMIE")
    parser.add_argument("--lookback-days", type=int, default=15,
                        help="Janela em dias, usada só com --no-full-refresh (0 = tudo).")
    parser.add_argument("--no-full-refresh", action="store_false", dest="completo",
                        help="Busca só o período recente; insere/atualiza sem remover ausentes.")
    args = parser.parse_args()

    print("Iniciando coleta de Pedidos de Venda - OMIE")
    if args.completo or args.lookback_days <= 0:
        pedidos = coletar_pedidos()
    else:
        de = (date.today() - timedelta(days=args.lookback_days)).strftime("%d/%m/%Y")
        ate = date.today().strftime("%d/%m/%Y")
        periodo = {"filtrar_por_data_de": de, "filtrar_por_data_ate": ate}
        pedidos = []
        # Incluídos, alterados, cancelados e faturados no período
        for filtros in (
            periodo,
            {**periodo, "filtrar_apenas_alteracao": "S"},
            {"data_cancelamento_de": de, "data_cancelamento_ate": ate},
            {"data_faturamento_de": de, "data_faturamento_ate": ate},
        ):
            pedidos += coletar_pedidos(filtros)

    print(f"Total de pedidos coletados: {len(pedidos)}")
    salvar_no_supabase(expandir_pedidos(pedidos), remover_ausentes=args.completo)
    return 0


# =======================================================================
# START
# =======================================================================
if __name__ == "__main__":
    raise SystemExit(main())
