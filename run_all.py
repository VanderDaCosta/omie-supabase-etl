from __future__ import annotations

import argparse
import os
import re
import smtplib
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path


@dataclass(frozen=True)
class RunResult:
    script: Path
    returncode: int
    seconds: float
    saved_path: str = ""
    stdout: str = ""
    stderr: str = ""


# ============================================================================
# MODO DE EXECUÇÃO
# 1 = incremental (padrão — usa lookback-days, faz merge, preserva histórico)
# 0 = full refresh (varre tudo da API, mais lento, sobrescreve o arquivo)
MODE = 1
# ============================================================================

def discover_scripts(folder: Path, pattern: str, exclude: set[str]) -> list[Path]:
    scripts = [p for p in folder.glob(pattern) if p.is_file() and p.name not in exclude]
    scripts.sort(key=lambda p: p.name.casefold())
    return scripts


def _detect_venv_python(folder: Path) -> Path | None:
    """Tenta encontrar um Python de virtualenv dentro da pasta (Windows/Linux)."""

    candidates = [
        folder / ".venv" / "Scripts" / "python.exe",  # Windows
        folder / ".venv" / "bin" / "python",  # Linux/macOS
        folder / "venv" / "Scripts" / "python.exe",
        folder / "venv" / "bin" / "python",
    ]
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    return None


def _check_required_modules(python_exe: str) -> tuple[bool, str]:
    """Valida se as libs básicas do projeto estão instaladas no interpretador escolhido."""

    code = (
        "import importlib.util; "
        "mods=['requests','pandas','supabase','dotenv']; "
        "missing=[m for m in mods if importlib.util.find_spec(m) is None]; "
        "print('OK' if not missing else 'MISSING:' + ','.join(missing))"
    )
    completed = subprocess.run(
        [python_exe, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (completed.stdout or "").strip()
    err = (completed.stderr or "").strip()
    if completed.returncode != 0:
        return False, (err or out or "Falha ao verificar dependências.")
    if out.startswith("OK"):
        return True, ""
    return False, out


def run_script(
    script: Path,
    python_exe: str,
    omie_app_key: str,
    omie_app_secret: str,
    *,
    lookback_days: int,
    full_refresh: bool,
    refresh_if_exists: bool,
) -> RunResult:
    start = time.perf_counter()

    cmd = [python_exe, str(script)]

    # Só passa --lookback-days se o próprio script declarar esta opção
    try:
        src = script.read_text(encoding="utf-8")
    except Exception:
        src = ""

    if "--lookback-days" in src:
        cmd.extend(["--lookback-days", str(max(0, int(lookback_days)))])

    if full_refresh and "--full-refresh" in src:
        cmd.append("--full-refresh")

    if refresh_if_exists and "--refresh-if-exists" in src:
        cmd.append("--refresh-if-exists")

    # Scripts por período: converte lookback -> start/end (mantém lista específica)
    script_name = script.name.casefold()
    if script_name in {"1-movimento_estoque.py", "1-movimentacao_estoque.py", "1-movimentoestoque_tabela.py"}:
        lb = max(0, int(lookback_days))
        di = date.today() - timedelta(days=lb)
        df = date.today()
        cmd.extend(["--start-date", di.isoformat(), "--end-date", df.isoformat()])

    env = os.environ.copy()
    # Injeta credenciais apenas para o subprocesso (não altera o sistema).
    env["OMIE_APP_KEY"] = omie_app_key
    env["OMIE_APP_SECRET"] = omie_app_secret
    # Força UTF-8 nos subprocessos para evitar UnicodeEncodeError com caracteres
    # como ✓, ⚠, etc. no console Windows (cp1252 por padrão).
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(script.parent),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        stdout, stderr = proc.communicate()
        returncode = proc.returncode
    except KeyboardInterrupt:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        raise

    elapsed = time.perf_counter() - start

    completed = subprocess.CompletedProcess(
        args=cmd,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )

    # Extrai o caminho do arquivo salvo a partir do output do script.
    saved_path = _extract_saved_path(completed.stdout + completed.stderr)

    return RunResult(
        script=script,
        returncode=completed.returncode,
        seconds=elapsed,
        saved_path=saved_path,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )


def format_seconds(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f}s"
    return f"{seconds/60:.1f}min"


def _extract_saved_path(output: str) -> str:
    """Procura nos prints do script o caminho do arquivo salvo (.xlsx ou .csv)."""
    # Padrões típicos: 'Exportando dados para /app/Base de Dados/xxx.xlsx'
    #                  '✓ Arquivo Excel criado com sucesso: xxx.xlsx'
    #                  linhas que contenham a extensão diretamente
    pattern = re.compile(r'[^\s"\']+([\\/][^\s"\',]+)?\.(xlsx|csv)', re.IGNORECASE)
    for line in reversed(output.splitlines()):
        m = pattern.search(line)
        if m:
            return m.group(0)
    return ""


def _load_dotenv_if_present(dotenv_path: Path) -> None:
    """Carrega um arquivo .env simples (KEY=VALUE) para o ambiente do processo.

    - Não sobrescreve variáveis já definidas no ambiente.
    - Suporta linhas comentadas (# ...) e valores com aspas simples/duplas.
    """

    try:
        if not dotenv_path.exists() or not dotenv_path.is_file():
            return

        for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue

            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if not key:
                continue

            # remove aspas de contorno ("..." ou '...')
            if len(value) >= 2 and ((value[0] == value[-1] == '"') or (value[0] == value[-1] == "'")):
                value = value[1:-1]

            if key not in os.environ:
                os.environ[key] = value

            # Compatibilidade: alguns .env antigos usam chaves em minúsculo.
            k_norm = key.strip().casefold()
            if k_norm == "omie_app_key" and "OMIE_APP_KEY" not in os.environ:
                os.environ["OMIE_APP_KEY"] = value
            if k_norm == "omie_app_secret" and "OMIE_APP_SECRET" not in os.environ:
                os.environ["OMIE_APP_SECRET"] = value
    except Exception:
        # Se der qualquer erro no .env, não impede a execução.
        return


def _build_email_html(results: list[RunResult], run_date: str, start_time: str, total_seconds: float) -> str:
    erros = [r for r in results if r.returncode != 0]
    status_geral = f"{len(erros)} ERRO(S)" if erros else "TUDO OK"

    linhas = ""
    for r in results:
        ok = r.returncode == 0
        cor = "#27ae60" if ok else "#c0392b"
        status_txt = "OK" if ok else f"ERRO({r.returncode})"
        linhas += (
            f"<p style='margin:4px 0;font-size:15px;'>"
            f"<span style='color:{cor};font-weight:bold;'>{status_txt}</span>"
            f" &mdash; {r.script.name}</p>\n"
        )
        if not ok:
            erro_detalhe = (r.stderr or r.stdout or "").strip()
            if erro_detalhe:
                tail = "\n".join(erro_detalhe.splitlines()[-10:])
                linhas += (
                    f"<pre style='margin:4px 0 12px 16px;padding:10px;background:#fff3f3;"
                    f"border-left:3px solid #c0392b;font-size:12px;white-space:pre-wrap'>"
                    f"{tail}</pre>\n"
                )

    return f"""<html><body style="font-family:Arial,sans-serif;color:#333;max-width:600px;margin:auto;">
  <p style="font-size:14px;color:#666;margin-bottom:16px;">
    Execu\u00e7\u00e3o em <strong>{run_date}</strong> &nbsp;|&nbsp;
    In\u00edcio: <strong>{start_time}</strong> &nbsp;|&nbsp;
    Status geral: <strong>{status_geral}</strong> &nbsp;|&nbsp;
    Tempo total: {format_seconds(total_seconds)}
  </p>
  {linhas}
  <p style="margin-top:24px;font-size:11px;color:#aaa;">Enviado automaticamente pelo run_all.py</p>
</body></html>"""


def _send_email_report(results: list[RunResult], run_date: str, start_time: str, total_seconds: float) -> None:
    email_from = os.getenv("EMAIL_FROM", "").strip()
    email_password = os.getenv("EMAIL_PASSWORD", "").strip()
    email_to = os.getenv("EMAIL_TO", "").strip()
    smtp_host = os.getenv("EMAIL_SMTP_HOST", "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("EMAIL_SMTP_PORT", "587"))

    if not email_from or not email_password or not email_to:
        print("Aviso: e-mail n\u00e3o configurado (.env sem EMAIL_FROM/EMAIL_PASSWORD/EMAIL_TO). Relat\u00f3rio n\u00e3o enviado.")
        return

    erros = [r for r in results if r.returncode != 0]
    status_geral = f"{len(erros)} ERRO(S)" if erros else "OK"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Relatório de execução — {run_date}"
    msg["From"] = email_from
    msg["To"] = email_to

    html = _build_email_html(results, run_date, start_time, total_seconds)
    msg.attach(MIMEText(html, "html", "utf-8"))

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(email_from, email_password)
            server.sendmail(email_from, [a.strip() for a in email_to.split(",")], msg.as_string())
        print(f"E-mail de conclus\u00e3o enviado para {email_to}.")
    except Exception as exc:
        print(f"Aviso: falha ao enviar e-mail de conclus\u00e3o: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Executa vários scripts Python em sequência, aguardando um intervalo entre a execução de cada arquivo."
        )
    )
    parser.add_argument(
        "--folder",
        default=str(Path(__file__).resolve().parent / "scripts"),
        help="Pasta onde estão os scripts (padrão: scripts/ ao lado do run_all.py).",
    )
    parser.add_argument(
        "--pattern",
        default="[12]-*.py",
        help="Padrão de busca (glob). Ex: '[12]-*.py' (padrão).",
    )
    # Intervalo APENAS entre scripts (não interfere em requisições dentro de cada script).
    # Mantém compatibilidade com o parâmetro antigo --delay-seconds.
    parser.add_argument(
        "--delay-between-scripts-seconds",
        "--delay-seconds",
        dest="delay_seconds",
        type=int,
        default=30,
        help=(
            "Tempo de espera entre a execução de cada script/arquivo, em segundos (padrão: 30). "
            "Não adiciona espera entre requisições dentro dos scripts."
        ),
    )
    parser.add_argument(
        "--python",
        default=None,
        help=(
            "Caminho do Python para rodar os scripts. Se omitido, tenta usar .venv da pasta; "
            "senão, usa o Python atual (sys.executable)."
        ),
    )
    parser.add_argument(
        "--omie-app-key",
        default=None,
        help="OMIE APP_KEY (padrão: usa env OMIE_APP_KEY).",
    )
    parser.add_argument(
        "--omie-app-secret",
        default=None,
        help="OMIE APP_SECRET (padrão: usa env OMIE_APP_SECRET).",
    )
    # Por padrão, este runner continua mesmo se um script falhar.
    # Isso evita que uma falha pontual (ex.: PipeRun indisponível) interrompa a atualização das demais tabelas.
    parser.add_argument(
        "--continue-on-error",
        action="store_true",
        default=True,
        help="(Compat) Mantido por compatibilidade. O padrão já é continuar mesmo se um script falhar.",
    )
    parser.add_argument(
        "--stop-on-error",
        action="store_true",
        help="Se um script falhar, interrompe a execução (comportamento antigo).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Só mostra a ordem dos scripts, sem executar.",
    )

    parser.add_argument(
        "--lookback-days",
        type=int,
        default=15,
        help=(
            "Janela incremental (dias) aplicada aos scripts que suportam --lookback-days e usada para calcular "
            "--start-date/--end-date nos scripts por período (padrão: 15)."
        ),
    )

    parser.add_argument(
        "--full-refresh",
        action="store_true",
        help=(
            "Repassa --full-refresh para os scripts que suportam. "
            "Use para forçar snapshot completo (pode ser mais lento)."
        ),
    )

    parser.add_argument(
        "--refresh-if-exists",
        action="store_true",
        help=(
            "Repassa --refresh-if-exists para os scripts que suportam. "
            "Use para regravar saída mesmo se não detectar mudanças."
        ),
    )

    parser.add_argument(
        "--mode",
        type=int,
        choices=[0, 1],
        default=MODE,  # valor padrão definido no topo do arquivo
        help=(
            "Modo de execução: "
            "1 = incremental (padrão, usa --lookback-days para buscar apenas dados recentes); "
            "0 = consulta completa (full refresh, ignora lookback e reprocessa tudo)."
        ),
    )

    args = parser.parse_args(argv)

    if args.delay_seconds < 0:
        print("--delay-between-scripts-seconds não pode ser negativo.", file=sys.stderr)
        return 2

    if args.lookback_days < 0:
        print("--lookback-days não pode ser negativo.", file=sys.stderr)
        return 2

    # Tenta carregar .env local (útil ao rodar pelo VS Code). Em Docker, normalmente já vem do ambiente.
    _load_dotenv_if_present(Path(__file__).resolve().parent / ".env")

    folder = Path(args.folder).resolve()
    if not folder.exists():
        print(f"Pasta não existe: {folder}", file=sys.stderr)
        return 2

    # Resolve qual Python usar para rodar os scripts.
    # Preferência:
    # 1) --python (se fornecido)
    # 2) .venv da pasta
    # 3) sys.executable (Python que está rodando o run_all.py)
    python_candidates: list[Path] = []
    if args.python:
        explicit = Path(args.python).expanduser()
        if not explicit.exists():
            print(f"Python não encontrado: {explicit}", file=sys.stderr)
            return 2
        python_candidates.append(explicit)
    else:
        venv_py = _detect_venv_python(folder)
        if venv_py:
            python_candidates.append(venv_py)
        python_candidates.append(Path(sys.executable))

    exclude = {Path(__file__).name}
    scripts = discover_scripts(folder=folder, pattern=args.pattern, exclude=exclude)

    if not scripts:
        print(f"Nenhum script encontrado em {folder} com pattern '{args.pattern}'.")
        return 0

    if args.dry_run:
        print("Ordem de execução:")
        for i, s in enumerate(scripts, start=1):
            print(f"  {i:02d}. {s.name}")
        return 0

    # Resolve credenciais: args têm precedência, senão lê do ambiente.
    omie_app_key = args.omie_app_key or os.getenv("OMIE_APP_KEY") or ""
    omie_app_secret = args.omie_app_secret or os.getenv("OMIE_APP_SECRET") or ""

    if not omie_app_key or not omie_app_secret:
        print(
            "Aviso: OMIE_APP_KEY/OMIE_APP_SECRET não configuradas. "
            "Scripts OMIE irão falhar; scripts sem OMIE (ex: PipeRun) continuarão normais."
        )

    python_exe: str | None = None
    last_detail = ""
    for cand in python_candidates:
        ok, detail = _check_required_modules(str(cand))
        if ok:
            python_exe = str(cand)
            break
        last_detail = detail

    if python_exe is None:
        chosen = str(python_candidates[0]) if python_candidates else sys.executable
        print("Dependências Python ausentes no interpretador selecionado.", file=sys.stderr)
        if last_detail:
            print(f"Detalhe: {last_detail}", file=sys.stderr)
        print("\nPara corrigir:", file=sys.stderr)
        print(f"  {chosen} -m pip install --upgrade pip", file=sys.stderr)
        print(f"  {chosen} -m pip install -r requirements.txt", file=sys.stderr)
        return 2

    # Se precisou cair para outro Python, avisa.
    if str(python_candidates[0]) != python_exe:
        print(f"Aviso: usando Python alternativo para evitar erro de import: {python_exe}")

    results: list[RunResult] = []

    is_full_refresh = args.mode == 0
    total = len(scripts)
    run_date = date.today().strftime("%d/%m/%Y")
    execucao_start = time.perf_counter()
    start_time = datetime.now().strftime("%H:%M:%S")

    for idx, script in enumerate(scripts, start=1):
        print(f"[{idx:02d}/{total:02d}] {run_date} | {script.name} | executando...")

        try:
            result = run_script(
                script,
                python_exe=python_exe,
                omie_app_key=omie_app_key,
                omie_app_secret=omie_app_secret,
                lookback_days=args.lookback_days,
                full_refresh=is_full_refresh,
                refresh_if_exists=bool(args.refresh_if_exists),
            )
        except KeyboardInterrupt:
            print(f"\n[INTERROMPIDO] Ctrl+C detectado durante '{script.name}'. Encerrando.", file=sys.stderr)
            break

        results.append(result)

        status = "OK" if result.returncode == 0 else f"ERRO({result.returncode})"
        path_info = result.saved_path if result.saved_path else "Supabase"
        print(f"[{idx:02d}/{total:02d}] {status} | {path_info} | {format_seconds(result.seconds)}")

        if result.returncode != 0:
            # Exibe as últimas linhas de saída para facilitar diagnóstico
            error_output = (result.stderr or result.stdout or "").strip()
            if error_output:
                tail = "\n".join(error_output.splitlines()[-20:])
                print(f"--- Saída do erro ({script.name}) ---")
                print(tail)
                print("---")

        if result.returncode != 0 and args.stop_on_error:
            print("[PARADO] --stop-on-error ativado.")
            break

        if idx != len(scripts) and args.delay_seconds:
            time.sleep(args.delay_seconds)

    print("\n--- Resumo ---")
    for r in results:
        status = "OK" if r.returncode == 0 else f"ERRO({r.returncode})"
        print(f"  {r.script.name}: {status} ({format_seconds(r.seconds)})")

    total_elapsed = time.perf_counter() - execucao_start
    _send_email_report(results, run_date, start_time, total_elapsed)

    # retorna 0 se todos rodaram ok; senão retorna o primeiro erro
    for r in results:
        if r.returncode != 0:
            return r.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
