# ETL Omie, PipeRun e Google Sheets para Supabase e Power BI

Coleta dados do ERP Omie, do CRM PipeRun e de uma planilha de metas, grava em um banco Supabase (PostgreSQL) e deixa as tabelas prontas para o Power BI. Atende duas empresas em um só fluxo.

> Versão de portfólio de um projeto real. Nomes de empresas, credenciais e dados foram removidos.

```mermaid
flowchart LR
    A[Omie] --> E[Scripts Python]
    B[PipeRun] --> E
    C[Google Sheets] --> E
    E -->|upsert por chave| D[(Supabase)]
    D --> P[Power BI]
```

## O problema

A primeira versão apagava cada tabela antes de gravar. Se a API falhasse no meio da coleta, o painel ficava com dados faltando e a execução ainda terminava como "OK".


## Como foi resolvido

O módulo [`comum.py`](scripts/comum.py) concentra as regras usadas por todos os scripts:

1. **Coleta tudo ou nada:** uma página que falha ou vem incompleta interrompe o script, e nada é removido do banco.
2. **Grava antes de remover:** faz upsert por chave, relê o banco e só então remove o que não existe mais na origem.
3. **Trava de segurança:** se mais de 50% da tabela fosse removida, o script para com erro. Para autorizar um caso legítimo, use `SYNC_MAX_REMOCAO_PCT=100`.
4. **Respeito aos limites da API:** os scripts rodam um por vez, com pausa, e param na hora se a Omie bloquear a chave.

Rodar de novo com os mesmos dados de origem deixa as tabelas iguais.

## Tabelas

| Assunto | Tabela | Chave única |
|---|---|---|
| Clientes | `clientes` | `codigo_cliente_omie` |
| Produtos | `produtos` | `codigo_produto` |
| Vendedores | `vendedores` | `codigo` |
| Vendas (NF-e) | `vendas` | `venda_id` |
| Pedidos | `status_pedidos` | `codigo_pedido` |
| Recebimentos de NF-e | `recebimentos_nfe_empresa_a` | `nidreceb` |
| Itens recebidos | `itens_recebimentos_nfe` | `item_id` |
| Contas a pagar | `contas_pagar_empresa_a`, `contas_pagar_empresa_b` | `ncodtitulo` |
| Contas correntes | `mov_contas_correntes_empresa_a`, `mov_contas_correntes_empresa_b` | `ncodlanc` |
| Movimentos financeiros | `movimentos_financeiros_empresa_a`, `movimentos_financeiros_empresa_b` | `mf_id` |
| Estoque atual | `estoque_posicao` | `ncodprod, codigo_local_estoque` |
| Estoque diário | `posicao_estoque` | `empresa, codigo_produto, codigo_local_estoque, data_posicao` |
| Auditoria de estoque | `estoque_posicao_auditoria` | `codigo_produto, codigo_local_estoque, data_posicao` |
| Histórico de estoque | `estoque_historico_mensal` | `data_referencia, ncodprod, codigo_local_estoque` |
| Movimento de estoque | `movimento_estoque` | `empresa, codigo_produto, data_movimento` |
| CRM | `piperun_deals`, `piperun_stages` | `id` |
| Metas | `metas` | `id` |

As tabelas precisam existir no Supabase, com a chave acima como `UNIQUE` ou chave primária. O repositório traz um exemplo de criação em [`sql/`](sql/estoque_posicao_auditoria.sql); as demais não estão incluídas.

## Como usar

Requer Python 3.11 ou mais recente.

```bash
pip install -r requirements.txt
cp .env.example .env # preencha com as suas credenciais
python run_all.py --dry-run # mostra a ordem, sem executar
python run_all.py # atualização incremental
python run_all.py --mode 0 # consulta completa
```

Para agendar às 06:30 e às 12:00:

- **Docker:** `docker compose up -d --build`
- **Windows:** execute `registrar_tarefa.ps1` como administrador

Com o e-mail configurado no `.env`, cada execução envia um resumo do resultado.

## Testes

Usam dados fictícios e não acessam a rede:

```bash
pip install -r requirements-dev.txt
pytest
```

## Estrutura

```
scripts/ coletas (1-*.py e 2-*.py), comum.py e config.py
sql/ exemplo de criação de tabela
docker/ agendador do container
tests/ testes da sincronização e da coleta
run_all.py executa as coletas em sequência
```

## Autor

**Vander Rosa** · [vanderrrosa@gmail.com](mailto:vanderrrosa@gmail.com)
