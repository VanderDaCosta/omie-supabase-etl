-- =======================================================================
-- Tabela: estoque_posicao_auditoria
-- Script relacionado: scripts/1-Estoque_Posicao_Tabela.py
-- Objetivo: auditoria histórica dia a dia da posição de estoque (OMIE ->
-- ListarPosEstoque) desde uma data inicial configurável até hoje, salva no Supabase.
--
-- Execute este script UMA VEZ no SQL Editor do Supabase antes de rodar o
-- script Python pela primeira vez.
-- =======================================================================

create table if not exists public.estoque_posicao_auditoria (
    id bigserial primary key,
    codigo_produto bigint,
    codigo_integracao text,
    codigo_sku text,
    descricao text,
    preco_unitario numeric,
    saldo numeric,
    custo_medio_contabil numeric,
    valor numeric,
    qtde_pendente numeric,
    estoque_minimo numeric,
    codigo_local_estoque bigint,
    qtde_reservada numeric,
    qtde_fisica numeric,
    data_posicao date not null,
    mes_referencia text not null,
    criado_em timestamptz not null default now(),

    constraint estoque_posicao_auditoria_unq
        unique (codigo_produto, codigo_local_estoque, data_posicao)
);

-- Índices de apoio às consultas mais comuns (filtro por mês / por data)
create index if not exists idx_estoque_posicao_auditoria_mes
    on public.estoque_posicao_auditoria (mes_referencia);

create index if not exists idx_estoque_posicao_auditoria_data
    on public.estoque_posicao_auditoria (data_posicao);
