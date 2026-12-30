#!/bin/sh
set -eu

# ---------------------------------------------------------------------------
# Configurações (podem ser sobrescritas por variáveis de ambiente no compose)
# ---------------------------------------------------------------------------
: "${TZ:=America/Sao_Paulo}"
: "${SCRIPTS_FOLDER:=/app}"
: "${PATTERN:=1-*.py}"
: "${DELAY_SECONDS:=20}"
: "${LOOKBACK_DAYS:=15}"
: "${CONTINUE_ON_ERROR:=1}"
: "${DRY_RUN:=0}"
: "${SCHEDULE_TIMES:=06:30,12:00}"

# ---------------------------------------------------------------------------
# Timezone
# ---------------------------------------------------------------------------
if [ -f "/usr/share/zoneinfo/$TZ" ]; then
  ln -snf "/usr/share/zoneinfo/$TZ" /etc/localtime
  echo "$TZ" > /etc/timezone
fi

cd /app

# ---------------------------------------------------------------------------
# Monta os flags extras para o run_all.py
# ---------------------------------------------------------------------------
EXTRA_FLAGS="--mode 1"
if [ "$CONTINUE_ON_ERROR" = "1" ]; then
  EXTRA_FLAGS="$EXTRA_FLAGS --continue-on-error"
fi
if [ "$DRY_RUN" = "1" ]; then
  EXTRA_FLAGS="$EXTRA_FLAGS --dry-run"
fi
export EXTRA_FLAGS

echo "[entrypoint] Horários agendados: ${SCHEDULE_TIMES} (TZ=${TZ})"
echo "[entrypoint] Pasta: ${SCRIPTS_FOLDER} | Pattern: ${PATTERN} | Delay: ${DELAY_SECONDS}s | Lookback: ${LOOKBACK_DAYS}d"

# ---------------------------------------------------------------------------
# Scheduler Python puro — dorme até o próximo horário, nunca sai com erro.
#
# CORREÇÃO DO BUG DE LOOP INFINITO:
#   O container usava `restart: unless-stopped` no docker-compose.
#   Quando qualquer script retornava erro (ex: 1-Status_Pedidos.py → exit 1),
#   o run_all.py também saía com exit 1, o que fazia o Docker reiniciar o
#   container imediatamente — ignorando o scheduler e recomeçando tudo.
#
#   Solução: o scheduler captura o exit code do run_all.py mas SEMPRE
#   continua o loop (nunca propaga o erro para o Docker).
# ---------------------------------------------------------------------------
cat > /scheduler.py << 'PYEOF'
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta

schedule_env = os.environ.get("SCHEDULE_TIMES", "06:30,12:00")
schedules = []
for part in schedule_env.split(","):
    h, m = part.strip().split(":")
    schedules.append((int(h), int(m)))

cmd = [
    sys.executable, "/app/run_all.py",
    "--folder", os.environ.get("SCRIPTS_FOLDER", "/app"),
    "--pattern", os.environ.get("PATTERN", "1-*.py"),
    "--delay-between-scripts-seconds", os.environ.get("DELAY_SECONDS", "20"),
    "--lookback-days", os.environ.get("LOOKBACK_DAYS", "15"),
]
extra = os.environ.get("EXTRA_FLAGS", "").split()
if extra:
    cmd.extend(extra)


def next_run_time():
    now = datetime.now()
    candidates = []
    for h, m in schedules:
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t <= now:
            t += timedelta(days=1)
        candidates.append(t)
    return min(candidates)


# Loop principal — nunca encerra (exit 0 ou erro nunca chegam ao Docker)
while True:
    nxt = next_run_time()
    secs = (nxt - datetime.now()).total_seconds()
    print(
        f"[scheduler] Próxima execução: {nxt.strftime('%d/%m/%Y %H:%M')} "
        f"(aguardando {secs / 3600:.1f}h / {secs / 60:.0f}min)",
        flush=True,
    )

    # Dorme em fatias de 30s para manter o processo responsivo
    while True:
        remaining = (nxt - datetime.now()).total_seconds()
        if remaining <= 0:
            break
        time.sleep(min(30, remaining))

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] === Iniciando execução ===", flush=True)

    try:
        # NÃO usa check=True — erros nos scripts individuais não devem
        # derrubar o scheduler nem fazer o Docker reiniciar o container.
        result = subprocess.run(cmd)
        exit_code = result.returncode
    except Exception as e:
        print(f"[scheduler] Exceção ao executar run_all.py: {e}", flush=True)
        exit_code = -1

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    status = "OK" if exit_code == 0 else f"ERRO (exit={exit_code})"
    print(f"[{ts}] === Execução finalizada: {status} ===", flush=True)

    # Pausa mínima para não recalcular o next_run_time no mesmo segundo/minuto
    time.sleep(61)
PYEOF

exec python3 /scheduler.py
