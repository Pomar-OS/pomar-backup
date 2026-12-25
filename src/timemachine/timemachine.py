#!/usr/bin/env python3
"""Time Machine: backups da pasta pessoal no estilo do macOS.

- Motor: rsync com --link-dest (links físicos). Um backup por pasta AAAA-MM-DD-HHMMSS em
  <destino>/Backups.backupdb/<máquina>/, mais o atalho "Mais Recente". O backup em curso fica em
  ".em-andamento" e só ganha o nome final, por renomeação atômica, quando termina.
- Retenção como no Mac: por hora nas últimas 24 h, diários no último mês e semanais depois disso. Quando o
  disco de backup fica sem espaço, os mais antigos são apagados.
- Ajustes (janela principal): liga/desliga, Selecionar Disco de Backup…, último/mais antigo/próximo backup,
  espaço livre, Opções (exclusões), Fazer Backup Automaticamente (timer de usuário do systemd) e
  Fazer Backup Agora com barra de progresso.
- Entrar no Time Machine (--restaurar [pasta]): o "espaço" com fundo estrelado, janelas empilhadas, linha do
  tempo à direita, setas ↑ ↓ e Restaurar / Cancelar.
- --backup-agora: faz um backup sem janela (usado pelo timer macbook-timemachine-backup.timer).

Variáveis para testes: MACBOOK_TM_ORIGEM, MACBOOK_TM_CONFIG, MACBOOK_TM_SYSTEMCTL, MACBOOK_TM_RSYNC,
MACBOOK_TM_MAQUINA, MACBOOK_TM_SEM_KIO.
"""
import errno
import fcntl
import json
import math
import os
import random
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

try:
    import marca                      # comum/marca.py: nomes da marca ativa (Pomar, ou o pacote instalado)
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'comum'))
    import marca
from PyQt5.QtCore import (QEasingCurve, QFileInfo, QMimeDatabase, QPointF, QProcess, QRectF, QSize, QTimer,
                          QVariantAnimation, Qt, pyqtSignal)
from PyQt5.QtGui import (QBrush, QColor, QFont, QFontMetrics, QIcon, QKeySequence, QLinearGradient, QPainter,
                         QPainterPath, QPalette, QPen, QPixmap, QPolygonF, QRadialGradient)
from PyQt5.QtWidgets import (QAbstractItemView, QAction, QApplication, QCheckBox, QDialog, QFileDialog, QFrame,
                             QHBoxLayout, QHeaderView, QLabel, QListWidget, QListWidgetItem, QMainWindow,
                             QMessageBox, QPushButton, QShortcut, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                             QWidget)

__version__ = '1.0.0'
AZUL = QColor(10, 132, 255)
LARANJA = QColor(255, 149, 0)
FORMATO = '%Y-%m-%d-%H%M%S'
RE_BACKUP = re.compile(r'^\d{4}-\d{2}-\d{2}-\d{6}$')
PASTA_DB = 'Backups.backupdb'
EM_ANDAMENTO = '.em-andamento'
MAIS_RECENTE = 'Mais Recente'
UNIDADE_TIMER = 'macbook-timemachine-backup.timer'
SERVIDOR = f'macbook-timemachine-{os.getuid()}'
GiB = 1024 ** 3
MESES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro', 'outubro',
         'novembro', 'dezembro']
INDISPONIVEL = 'Disco de backup indisponível'

# Exclusões fixas (padrões do rsync, ancorados na pasta pessoal)
EXCLUSOES_PADRAO = [
    '/.cache/', '/.local/share/Trash/', '/snap/*/common/.cache/', '*.tmp',
    '/.config/google-chrome/*/Cache/', '/.config/google-chrome/*/Code Cache/', '/.config/google-chrome/*/GPUCache/',
    '/.config/google-chrome/*/Service Worker/CacheStorage/', '/.config/google-chrome/*/Service Worker/ScriptCache/',
    '/.config/google-chrome/GrShaderCache/', '/.config/google-chrome/ShaderCache/',
    '/.config/google-chrome/component_crx_cache/',
    '/.config/chromium/*/Cache/', '/.config/chromium/*/Code Cache/', '/.config/chromium/*/GPUCache/',
    '/.config/chromium/*/Service Worker/CacheStorage/', '/.config/chromium/GrShaderCache/',
    '/.mozilla/firefox/*/cache2/', '/.mozilla/firefox/*/startupCache/', '/.mozilla/firefox/*/thumbnails/',
    '/snap/firefox/common/.mozilla/firefox/*/cache2/',
]


# ---------------------------------------------------------------- caminhos e configuração
def origem():
    return os.path.realpath(os.environ.get('MACBOOK_TM_ORIGEM') or os.path.expanduser('~'))


def caminho_config():
    if os.environ.get('MACBOOK_TM_CONFIG'):
        return os.environ['MACBOOK_TM_CONFIG']
    base = os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config')
    return os.path.join(base, 'macbook-timemachine', 'config.json')


def caminho_estado():
    return os.path.join(os.path.dirname(caminho_config()), 'estado.json')


def maquina():
    return os.environ.get('MACBOOK_TM_MAQUINA') or socket.gethostname() or 'macbook'


def _ler_json(caminho):
    try:
        with open(caminho) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _gravar_json(caminho, dados):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    tmp = f'{caminho}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    os.replace(tmp, caminho)


def ler_config():
    cfg = {'destino': '', 'ativo': False, 'automatico': True, 'exclusoes': []}
    cfg.update(_ler_json(caminho_config()))
    if not isinstance(cfg.get('exclusoes'), list):
        cfg['exclusoes'] = []
    return cfg


def gravar_config(cfg):
    _gravar_json(caminho_config(), cfg)


def ler_estado():
    return _ler_json(caminho_estado())


def gravar_estado(**mudancas):
    e = ler_estado()
    e.update(mudancas)
    try:
        _gravar_json(caminho_estado(), e)
    except OSError:
        pass
    return e


def processo_vivo(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def backup_em_curso():
    """Estado do backup em andamento (de qualquer processo) ou None."""
    e = ler_estado()
    if e.get('fase') and processo_vivo(e.get('pid')):
        return e
    return None


# ---------------------------------------------------------------- destino e backups
def pasta_backups(destino):
    return os.path.join(destino, PASTA_DB, maquina())


def destino_disponivel(destino):
    """O disco está montado e é o nosso: tem Backups.backupdb e aceita escrita."""
    if not destino:
        return False
    db = os.path.join(destino, PASTA_DB)
    return os.path.isdir(db) and os.access(db, os.W_OK | os.X_OK)


def preparar_destino(destino):
    os.makedirs(pasta_backups(destino), exist_ok=True)


def data_do_nome(nome):
    if not RE_BACKUP.match(nome):
        return None
    try:
        return datetime.strptime(nome, FORMATO)
    except ValueError:
        return None


def listar_backups(destino):
    """[(datetime, caminho)] do mais antigo ao mais recente."""
    base = pasta_backups(destino) if destino else ''
    try:
        nomes = os.listdir(base)
    except OSError:
        return []
    out = []
    for n in nomes:
        d = data_do_nome(n)
        c = os.path.join(base, n)
        if d and os.path.isdir(c) and not os.path.islink(c):
            out.append((d, c))
    return sorted(out)


def espaco(caminho):
    """(livre, total) em bytes, ou (None, None)."""
    try:
        s = os.statvfs(caminho)
        return s.f_bavail * s.f_frsize, s.f_blocks * s.f_frsize
    except OSError:
        return None, None


def espaco_minimo(total):
    """Folga que o disco de backup deve manter: 5% ou 1 GB, o que for maior."""
    return max(GiB, int((total or 0) * 0.05))


# ---------------------------------------------------------------- retenção (lógica pura)
def faixa_retencao(d, agora):
    idade = agora - d
    if idade < timedelta(0):
        return ('futuro', d)
    if idade < timedelta(hours=24):
        return ('hora', d.year, d.month, d.day, d.hour)
    if idade < timedelta(days=30):
        return ('dia', d.date())
    ano, semana, _ = d.isocalendar()
    return ('semana', ano, semana)


def backups_a_apagar(datas, agora):
    """Backups que a retenção descarta: fica o mais recente de cada hora (24 h), de cada dia (30 dias) e de
    cada semana (antes disso). O backup mais recente de todos nunca sai."""
    guardados = {}
    for d in sorted(set(datas), reverse=True):
        guardados.setdefault(faixa_retencao(d, agora), d)
    manter = set(guardados.values())
    if datas:
        manter.add(max(datas))
    return sorted(d for d in set(datas) if d not in manter)


def antigo_para_liberar(datas, livre, minimo):
    """O backup a apagar por falta de espaço (o mais antigo), ou None. Nunca o único/mais recente."""
    if livre is None or livre >= minimo or len(datas) < 2:
        return None
    return min(datas)


# ---------------------------------------------------------------- exclusões
def _escapar_rsync(rel):
    return re.sub(r'([*?\[\\])', r'\\\1', rel)


def regra_para(caminho, base):
    """Padrão do rsync que exclui `caminho` (absoluto) dentro de `base`, ou None se estiver fora."""
    c = os.path.realpath(caminho)
    try:
        rel = os.path.relpath(c, base)
    except ValueError:
        return None
    if rel.startswith('..') or os.path.isabs(rel):
        return None
    if rel == '.':
        return None
    return '/' + _escapar_rsync(rel) + ('/' if os.path.isdir(c) else '')


def regras_exclusao(base, destino='', extras=()):
    r = list(EXCLUSOES_PADRAO)
    if destino:
        d = os.path.realpath(destino)
        if d == base:
            r.append('/' + PASTA_DB + '/')
        else:
            x = regra_para(d, base)
            if x:
                r.append(x if x.endswith('/') else x + '/')
    for e in extras:
        x = regra_para(os.path.expanduser(e), base)
        if x and x not in r:
            r.append(x)
    return r


# ---------------------------------------------------------------- rsync
RE_PROGRESSO = re.compile(r'^\s*([\d.,]+)\s+(\d{1,3})%\s+(\S+/s)\s+(\d+:\d{2}:\d{2})'
                          r'(?:\s+\(xfr#(\d+), (?:ir|to)-chk=(\d+)/(\d+)\))?')


def ler_progresso(linha):
    """Interpreta uma linha de `rsync --info=progress2`."""
    m = RE_PROGRESSO.match(linha)
    if not m:
        return None
    p = {'bytes': int(re.sub(r'[.,]', '', m.group(1))), 'pct': min(100, int(m.group(2))),
         'velocidade': m.group(3), 'restante': m.group(4)}
    if m.group(7):
        total, falta = int(m.group(7)), int(m.group(6))
        p['arquivos'] = total
        p['verificados'] = total - falta
    return p


def comando_rsync(base, alvo, anterior, regras):
    cmd = [os.environ.get('MACBOOK_TM_RSYNC', 'rsync'), '-aHx', '--delete', '--delete-excluded', '--numeric-ids',
           '--info=progress2', '--no-inc-recursive']
    cmd += ['--exclude=' + r for r in regras]
    if anterior:
        cmd.append('--link-dest=' + anterior)
    cmd += [base.rstrip('/') + '/', alvo.rstrip('/') + '/']
    if shutil.which('ionice') and not os.environ.get('MACBOOK_TM_RSYNC'):
        cmd = ['ionice', '-c', '3'] + cmd
    return cmd


def _remover_somente_leitura(func, caminho, _exc):
    try:
        os.chmod(os.path.dirname(caminho), 0o700)
        if not os.path.islink(caminho):
            os.chmod(caminho, 0o700)
        func(caminho)
    except OSError:
        pass


def apagar_backup(caminho):
    """Apaga um backup (só pastas com nome de backup dentro de Backups.backupdb)."""
    nome = os.path.basename(caminho.rstrip('/'))
    pai = os.path.dirname(caminho.rstrip('/'))
    if not (RE_BACKUP.match(nome) or nome == EM_ANDAMENTO) or os.path.basename(os.path.dirname(pai)) != PASTA_DB:
        raise ValueError(f'recusado: {caminho} não é um backup')
    lixo = os.path.join(pai, '.apagando-' + nome)
    os.rename(caminho, lixo)
    shutil.rmtree(lixo, onerror=_remover_somente_leitura)


def _limpar_restos(base):
    for n in os.listdir(base):
        if n.startswith('.apagando-'):
            shutil.rmtree(os.path.join(base, n), onerror=_remover_somente_leitura)


def _atualizar_mais_recente(base, nome):
    tmp = os.path.join(base, f'.mais-recente-{os.getpid()}')
    try:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(nome, tmp)
        os.replace(tmp, os.path.join(base, MAIS_RECENTE))
    except OSError:                    # sistema de arquivos sem links simbólicos (FAT, alguns NAS)
        pass


class Trava:
    """Um backup por vez (timer e botão podem coincidir)."""

    def __init__(self):
        self.f = None

    def __enter__(self):
        c = os.path.join(os.path.dirname(caminho_config()), 'backup.lock')
        os.makedirs(os.path.dirname(c), exist_ok=True)
        self.f = open(c, 'w')
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.f.close()
            self.f = None
        return self.f is not None

    def __exit__(self, *a):
        if self.f:
            self.f.close()


def fazer_backup(progresso=None, parar=None, agora=None, medir_espaco=espaco, log=None):
    """Faz um backup completo. Devolve (resultado, mensagem): ok, indisponivel, ocupado, cancelado, erro."""
    log = log or (lambda m: None)
    cfg = ler_config()
    destino = cfg.get('destino', '')
    if not destino_disponivel(destino):
        gravar_estado(fase=None, resultado='indisponivel', mensagem=INDISPONIVEL,
                      quando=datetime.now().isoformat(timespec='seconds'))
        return 'indisponivel', INDISPONIVEL
    with Trava() as minha:
        if not minha:
            return 'ocupado', 'Já há um backup em andamento'
        return _fazer_backup(cfg, destino, progresso, parar, agora, medir_espaco, log)


def _fazer_backup(cfg, destino, progresso, parar, agora, medir_espaco, log):
    base = pasta_backups(destino)
    os.makedirs(base, exist_ok=True)
    _limpar_restos(base)
    agora = agora or datetime.now()
    existentes = listar_backups(destino)
    nome = agora.strftime(FORMATO)
    while os.path.exists(os.path.join(base, nome)):
        agora += timedelta(seconds=1)
        nome = agora.strftime(FORMATO)
    tmp = os.path.join(base, EM_ANDAMENTO)
    if os.path.islink(tmp) or (os.path.exists(tmp) and not os.path.isdir(tmp)):
        os.unlink(tmp)
    os.makedirs(tmp, exist_ok=True)
    org = origem()
    regras = regras_exclusao(org, destino, cfg.get('exclusoes', []))
    inicio = datetime.now().isoformat(timespec='seconds')
    gravar_estado(fase='preparando', pid=os.getpid(), inicio=inicio, pct=0, bytes=0)
    log(f'Backup de {org} para {base}/{nome}')

    def liberar():
        nonlocal existentes
        livre, total = medir_espaco(destino)
        d = antigo_para_liberar([x[0] for x in existentes], livre, espaco_minimo(total))
        if d is None:
            return False
        c = dict(existentes)[d]
        log(f'Pouco espaço: apagando o backup de {d}')
        apagar_backup(c)
        existentes = [x for x in existentes if x[0] != d]
        return True

    while liberar():
        pass
    rc, saida = None, []
    for _tentativa in range(6):
        anterior = existentes[-1][1] if existentes else None
        rc, saida = _rodar_rsync(comando_rsync(org, tmp, anterior, regras), progresso, parar)
        if rc == 'cancelado':
            gravar_estado(fase=None, resultado='cancelado', mensagem='Backup interrompido',
                          quando=datetime.now().isoformat(timespec='seconds'))
            return 'cancelado', 'Backup interrompido'
        sem_espaco = rc == 11 or any('No space left' in s for s in saida)
        if rc in (0, 23, 24) or not sem_espaco:
            break
        d = antigo_para_liberar([x[0] for x in existentes], 0, 1)
        if d is None:
            break
        log(f'Disco cheio: apagando o backup de {d}')
        apagar_backup(dict(existentes)[d])
        existentes = [x for x in existentes if x[0] != d]
    if rc not in (0, 23, 24):
        msg = 'O backup falhou' + (f': {saida[-1]}' if saida else f' (rsync {rc})')
        if rc == 11 or any('No space left' in s for s in saida):
            msg = 'Não há espaço suficiente no disco de backup'
        gravar_estado(fase=None, resultado='erro', mensagem=msg, quando=datetime.now().isoformat(timespec='seconds'))
        log(msg)
        return 'erro', msg
    final = os.path.join(base, nome)
    os.rename(tmp, final)
    _atualizar_mais_recente(base, nome)
    datas = [x[0] for x in existentes] + [agora]
    caminhos = dict(existentes)
    for d in backups_a_apagar(datas, agora):
        if d in caminhos:
            log(f'Retenção: apagando o backup de {d}')
            apagar_backup(caminhos.pop(d))
    existentes = sorted(caminhos.items()) + [(agora, final)]
    while liberar():
        pass
    aviso = '' if rc == 0 else 'Alguns arquivos não puderam ser copiados'
    gravar_estado(fase=None, resultado='ok', mensagem=aviso, quando=datetime.now().isoformat(timespec='seconds'),
                  pct=100)
    log(f'Backup concluído: {nome}' + (f' ({aviso})' if aviso else ''))
    return 'ok', aviso


def _rodar_rsync(cmd, progresso, parar):
    env = dict(os.environ, LC_ALL='C', LANG='C')
    try:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    except OSError as e:
        return 127, [str(e)]
    saida, resto, ultimo = [], b'', 0.0
    fd = p.stdout.fileno()
    while True:
        if parar and parar():
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
            return 'cancelado', saida
        try:
            bloco = os.read(fd, 8192)
        except InterruptedError:
            continue
        partes = re.split(rb'[\r\n]', resto + bloco)
        resto = partes.pop() if bloco else b''
        for parte in partes:
            linha = parte.decode('utf-8', 'replace').strip()
            if not linha:
                continue
            pr = ler_progresso(linha)
            if pr:
                agora = time.monotonic()
                if agora - ultimo >= 0.5 or pr['pct'] == 100:
                    ultimo = agora
                    gravar_estado(fase='copiando', pid=os.getpid(), pct=pr['pct'], bytes=pr['bytes'],
                                  restante=pr['restante'])
                    if progresso:
                        progresso(pr)
            else:
                saida = (saida + [linha])[-30:]
        if not bloco:
            break
    rc = p.wait()
    if parar and parar():
        return 'cancelado', saida
    return rc, saida


# ---------------------------------------------------------------- timer do systemd
def systemctl(*args):
    cmd = [os.environ.get('MACBOOK_TM_SYSTEMCTL', 'systemctl'), '--user'] + list(args)
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def timer_desejado(cfg):
    return bool(cfg.get('ativo') and cfg.get('automatico') and cfg.get('destino'))


def aplicar_timer(cfg):
    return systemctl('enable' if timer_desejado(cfg) else 'disable', '--now', UNIDADE_TIMER)


def proximo_backup(cfg, agora=None):
    if not timer_desejado(cfg):
        return None
    agora = agora or datetime.now()
    return agora.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)


# ---------------------------------------------------------------- volumes externos
SISTEMA = {'/', '/boot', '/boot/efi', '/home', '/usr', '/var', '/tmp', '/opt', '/srv', '[SWAP]'}
PROIBIDOS = {'sda2', 'sda3'}           # macOS e Recovery: nunca


def _sai_json(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ''


def listar_volumes(lsblk_json=None, findmnt_json=None):
    """Discos removíveis/externos montados e compartilhamentos de rede: [{ponto, nome, fs, rede}]."""
    if lsblk_json is None:
        lsblk_json = _sai_json(['lsblk', '-J', '-b', '-o', 'NAME,PATH,TYPE,SIZE,FSTYPE,LABEL,MOUNTPOINT,'
                                'MOUNTPOINTS,RM,HOTPLUG,TRAN'])
    if findmnt_json is None:
        findmnt_json = _sai_json(['findmnt', '-J', '-o', 'TARGET,SOURCE,FSTYPE', '-t',
                                  'cifs,smb3,nfs,nfs4,fuse.sshfs,fuse.rclone,davfs'])
    vols, vistos = [], set()
    try:
        arvore = json.loads(lsblk_json or '{}').get('blockdevices', [])
    except ValueError:
        arvore = []

    def andar(devs, externo_pai=False):
        for d in devs:
            nome = d.get('name', '')
            externo = externo_pai or bool(d.get('rm')) or bool(d.get('hotplug')) or d.get('tran') == 'usb'
            pontos = [p for p in (d.get('mountpoints') or []) if p] or ([d['mountpoint']] if d.get('mountpoint') else [])
            if nome not in PROIBIDOS and not os.path.basename(d.get('path') or '') in PROIBIDOS:
                for p in pontos:
                    if p in SISTEMA or p.startswith('/snap/') or p.startswith('/boot'):
                        continue
                    if externo or p.startswith(('/media/', '/run/media/', '/mnt/')):
                        if p not in vistos:
                            vistos.add(p)
                            vols.append({'ponto': p, 'nome': d.get('label') or os.path.basename(p) or nome,
                                         'fs': d.get('fstype') or '', 'rede': False})
            andar(d.get('children') or [], externo)
    andar(arvore)
    try:
        fs = json.loads(findmnt_json or '{}').get('filesystems', [])
    except ValueError:
        fs = []

    def andar_mnt(lista):
        for m in lista:
            p = m.get('target')
            if p and p not in vistos:
                vistos.add(p)
                vols.append({'ponto': p, 'nome': os.path.basename(p) or m.get('source', p), 'fs': m.get('fstype', ''),
                             'rede': True})
            andar_mnt(m.get('children') or [])
    andar_mnt(fs)
    return vols


# ---------------------------------------------------------------- restauração
def nome_original(pasta, nome):
    """'relatorio.txt' → 'relatorio (original).txt', sem colidir com o que já existe."""
    base, ext = os.path.splitext(nome)
    if os.path.isdir(os.path.join(pasta, nome)) or base.startswith('.') and not ext:
        base, ext = nome, ''
    n = 1
    while True:
        cand = f'{base} (original){ext}' if n == 1 else f'{base} (original {n}){ext}'
        if not os.path.lexists(os.path.join(pasta, cand)):
            return cand
        n += 1


def _usar_kio():
    return bool(shutil.which('kioclient5')) and not os.environ.get('MACBOOK_TM_SEM_KIO')


def _mover(a, b):
    if _usar_kio():
        if subprocess.run(['kioclient5', '--noninteractive', 'move', a, b], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0 and os.path.lexists(b):
            return
    os.rename(a, b)


def _copiar(a, b):
    if _usar_kio():
        if subprocess.run(['kioclient5', '--noninteractive', 'copy', a, b], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0 and os.path.lexists(b):
            return
    if os.path.isdir(a) and not os.path.islink(a):
        shutil.copytree(a, b, symlinks=True)
    else:
        shutil.copy2(a, b, follow_symlinks=False)


def restaurar_itens(pasta_backup, pasta_destino, nomes):
    """Copia `nomes` de pasta_backup para pasta_destino. Se o item já existe, o atual vira
    "nome (original)" e os dois ficam. Devolve [(nome, nome_dado_ao_atual ou None)]."""
    os.makedirs(pasta_destino, exist_ok=True)
    feitos = []
    for n in nomes:
        a, b = os.path.join(pasta_backup, n), os.path.join(pasta_destino, n)
        if not os.path.lexists(a):
            continue
        renomeado = None
        if os.path.lexists(b):
            renomeado = nome_original(pasta_destino, n)
            _mover(b, os.path.join(pasta_destino, renomeado))
        _copiar(a, b)
        feitos.append((n, renomeado))
    return feitos


# ---------------------------------------------------------------- textos
def tamanho_legivel(n):
    if n is None:
        return '—'
    for u in ('bytes', 'KB', 'MB', 'GB', 'TB'):
        if n < 1000 or u == 'TB':
            if u == 'bytes':
                return '1 byte' if n == 1 else f'{n:.0f} bytes'
            return f'{n:.1f} {u}'.replace('.', ',')
        n /= 1000


def data_legivel(d, agora=None):
    if d is None:
        return 'Nenhum'
    agora = agora or datetime.now()
    hora = d.strftime('%H:%M')
    if d.date() == agora.date():
        return f'Hoje, {hora}'
    if d.date() == (agora - timedelta(days=1)).date():
        return f'Ontem, {hora}'
    if d.date() == (agora + timedelta(days=1)).date():
        return f'Amanhã, {hora}'
    return f'{d.day} de {MESES[d.month - 1]} de {d.year}, {hora}'


def data_curta(d, agora=None):
    agora = agora or datetime.now()
    if d.date() == agora.date():
        return f'Hoje, {d:%H:%M}'
    if d.date() == (agora - timedelta(days=1)).date():
        return f'Ontem, {d:%H:%M}'
    ano = '' if d.year == agora.year else f' de {d.year}'
    return f'{d.day} de {MESES[d.month - 1][:3]}{ano}, {d:%H:%M}'


# ---------------------------------------------------------------- aparência
def tema_escuro():
    try:          # a escolha do usuário (macbook-aparencia) manda; a paleta é o plano B
        with open(os.path.expanduser('~/.config/macbook-aparencia')) as f:
            return f.read().strip() == 'escuro'
    except OSError:
        return QApplication.palette().color(QPalette.Window).lightness() < 128


def cores():
    if tema_escuro():
        return {'fundo': QColor(30, 30, 32), 'cartao': QColor(255, 255, 255, 14), 'borda': QColor(255, 255, 255, 26),
                'texto': QColor(236, 236, 240), 'sub': QColor(160, 160, 166), 'trilho': QColor(255, 255, 255, 36)}
    return {'fundo': QColor(236, 236, 238), 'cartao': QColor(255, 255, 255, 190), 'borda': QColor(0, 0, 0, 22),
            'texto': QColor(28, 28, 30), 'sub': QColor(110, 110, 116), 'trilho': QColor(0, 0, 0, 26)}


def icone_tm(tam):
    """Ícone do Time Machine desenhado (não depende do tema estar carregado)."""
    px = QPixmap(tam, tam)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(tam / 100, tam / 100)
    g = QLinearGradient(0, 4, 0, 96)
    g.setColorAt(0, QColor(68, 205, 150))
    g.setColorAt(1, QColor(18, 128, 98))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawEllipse(QRectF(4, 4, 92, 92))
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(QRectF(21, 21, 58, 58))
    p.setPen(QPen(QColor(60, 60, 64), 1.6))
    for k in range(12):
        a = math.radians(k * 30)
        r1, r2 = (23, 27) if k % 3 else (21, 27)
        p.drawLine(QPointF(50 + r1 * math.sin(a), 50 - r1 * math.cos(a)),
                   QPointF(50 + r2 * math.sin(a), 50 - r2 * math.cos(a)))
    p.setPen(QPen(QColor(30, 30, 34), 4, Qt.SolidLine, Qt.RoundCap))
    p.drawLine(QPointF(50, 50), QPointF(50, 32))
    p.drawLine(QPointF(50, 50), QPointF(63, 57))
    p.setPen(QPen(QColor(255, 255, 255, 235), 5.5, Qt.SolidLine, Qt.RoundCap))
    p.drawArc(QRectF(11, 11, 78, 78), 115 * 16, 300 * 16)          # seta anti-horária em volta
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 235))
    a = math.radians(115)
    cx, cy = 50 + 39 * math.cos(a), 50 - 39 * math.sin(a)
    p.drawPolygon(QPolygonF([QPointF(cx - 9, cy - 4), QPointF(cx + 7, cy - 9), QPointF(cx + 2, cy + 8)]))
    p.end()
    return px


def simbolo(nome, cor, tam=18):
    px = QPixmap(tam, tam)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(tam / 24, tam / 24)
    p.setPen(QPen(cor, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    if nome == 'cima':
        p.drawPolyline(QPolygonF([QPointF(5, 15), QPointF(12, 8), QPointF(19, 15)]))
    elif nome == 'baixo':
        p.drawPolyline(QPolygonF([QPointF(5, 9), QPointF(12, 16), QPointF(19, 9)]))
    elif nome == 'voltar':
        p.drawPolyline(QPolygonF([QPointF(15, 5), QPointF(8, 12), QPointF(15, 19)]))
    elif nome == 'pasta':
        cam = QPainterPath()
        cam.moveTo(2.5, 7)
        cam.lineTo(2.5, 19)
        cam.lineTo(21.5, 19)
        cam.lineTo(21.5, 8)
        cam.lineTo(11, 8)
        cam.lineTo(9, 5)
        cam.lineTo(3.5, 5)
        cam.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(cor.red(), cor.green(), cor.blue(), 255))
        p.drawPath(cam)
    elif nome == 'doc':
        cam = QPainterPath()
        cam.moveTo(5, 2.5)
        cam.lineTo(14, 2.5)
        cam.lineTo(19, 7.5)
        cam.lineTo(19, 21.5)
        cam.lineTo(5, 21.5)
        cam.closeSubpath()
        p.setBrush(QColor(255, 255, 255))
        p.setPen(QPen(QColor(150, 150, 156), 1.2))
        p.drawPath(cam)
        p.drawLine(QPointF(14, 2.5), QPointF(14, 7.5))
        p.drawLine(QPointF(14, 7.5), QPointF(19, 7.5))
    elif nome == 'disco':
        p.drawRoundedRect(QRectF(3, 6, 18, 12), 2.5, 2.5)
        p.setBrush(cor)
        p.drawEllipse(QPointF(17, 12), 1, 1)
    elif nome == 'rede':
        p.drawEllipse(QRectF(3, 3, 18, 18))
        p.drawLine(QPointF(3, 12), QPointF(21, 12))
        p.drawEllipse(QRectF(8, 3, 8, 18))
    p.end()
    return px


def icone_arquivo(caminho, pasta, tam=18):
    db = QMimeDatabase()
    if pasta:
        i = QIcon.fromTheme('folder')       # o de 16 px do MacTahoe é só contorno: usa o grande reduzido
        return QIcon(i.pixmap(48)) if not i.isNull() else QIcon(simbolo('pasta', QColor(80, 170, 245), tam))
    m = db.mimeTypeForFile(caminho, QMimeDatabase.MatchExtension)
    i = QIcon.fromTheme(m.iconName(), QIcon.fromTheme(m.genericIconName()))
    return i if not i.isNull() else QIcon(simbolo('doc', QColor(0, 0, 0), tam))


class Fundo(QWidget):
    """Fundo pintado à mão: o Kvantum ignora o fundo vindo de folha de estilo."""

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), cores()['fundo'])


class Rotulo(QLabel):
    def __init__(self, texto='', tam=13, negrito=False, sub=False, cor=None):
        super().__init__(texto)
        self.sub, self.cor = sub, cor
        f = self.font()
        f.setPixelSize(tam)
        f.setBold(negrito)
        self.setFont(f)
        self.atualizar_cor()

    def atualizar_cor(self, cor=None):
        if cor is not None:
            self.cor = cor
        c = self.cor or (cores()['sub'] if self.sub else cores()['texto'])
        self.setStyleSheet(f'color: {c.name()}; background: transparent;')


class Chave(QWidget):
    """O interruptor grande do Time Machine (Desligado | Ligado)."""
    alternado = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.ligado = False
        self.setFixedSize(176, 40)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(marca.nome('timemachine'))

    def definir(self, v):
        self.ligado = bool(v)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = cores()
        f = QFont(self.font())
        f.setPixelSize(10)
        f.setBold(True)
        p.setFont(f)
        trilho = QRectF(59, 8, 58, 24)
        p.setPen(c['sub'] if self.ligado else c['texto'])
        p.drawText(QRectF(0, 0, 51, 40), Qt.AlignRight | Qt.AlignVCenter, 'DESLIG.')
        p.setPen(c['texto'] if self.ligado else c['sub'])
        p.drawText(QRectF(125, 0, 51, 40), Qt.AlignLeft | Qt.AlignVCenter, 'LIGADO')
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(52, 199, 89) if self.ligado else c['trilho'])
        p.drawRoundedRect(trilho, 12, 12)
        x = trilho.right() - 22 if self.ligado else trilho.left() + 2
        p.setBrush(QColor(0, 0, 0, 40))
        p.drawEllipse(QRectF(x, trilho.top() + 3, 20, 20))
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QRectF(x, trilho.top() + 2, 20, 20))

    def mouseReleaseEvent(self, e):
        if self.rect().contains(e.pos()):
            self.alternar()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Space, Qt.Key_Return):
            self.alternar()
        else:
            super().keyPressEvent(e)

    def alternar(self):
        self.definir(not self.ligado)
        self.alternado.emit(self.ligado)


class BarraProgresso(QWidget):
    def __init__(self):
        super().__init__()
        self.valor = 0
        self.indeterminado = False
        self.fase = 0.0
        self.setFixedHeight(8)
        self.t = QTimer(self)
        self.t.timeout.connect(self._passo)

    def definir(self, v, indeterminado=False):
        self.valor = max(0, min(100, int(v)))
        self.indeterminado = indeterminado
        (self.t.start(40) if indeterminado else self.t.stop())
        self.update()

    def _passo(self):
        self.fase = (self.fase + 0.02) % 1.0
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0, 1, 0, -1)
        p.setPen(Qt.NoPen)
        p.setBrush(cores()['trilho'])
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        p.setBrush(AZUL)
        if self.indeterminado:
            w = r.width() * 0.25
            x = r.left() + (r.width() + w) * self.fase - w
            p.setClipRect(r)
            p.drawRoundedRect(QRectF(x, r.top(), w, r.height()), r.height() / 2, r.height() / 2)
        elif self.valor:
            p.drawRoundedRect(QRectF(r.left(), r.top(), max(r.height(), r.width() * self.valor / 100), r.height()),
                              r.height() / 2, r.height() / 2)


def focar(janela):
    if shutil.which('wmctrl'):           # o KWin às vezes abre sem foco (prevenção de roubo de foco)
        QTimer.singleShot(250, lambda: subprocess.call(['wmctrl', '-ia', hex(int(janela.winId()))],
                                                       stderr=subprocess.DEVNULL))


# ---------------------------------------------------------------- diálogos
class DialogoDisco(QDialog):
    """Selecionar Disco de Backup…: discos externos montados, compartilhamentos de rede ou outra pasta."""

    def __init__(self, pai=None, volumes=None, atual=''):
        super().__init__(pai)
        self.setWindowTitle('Selecionar Disco de Backup')
        self.escolhido = None
        self.remover = False
        self.resize(460, 380)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.addWidget(Rotulo(marca.texto('Selecione um disco para os backups {do:timemachine}'), 14, True))
        self.lista = QListWidget()
        self.lista.setIconSize(QSize(28, 28))
        self.lista.setSpacing(2)
        lay.addWidget(self.lista, 1)
        c = cores()
        for v in volumes if volumes is not None else listar_volumes():
            livre, total = espaco(v['ponto'])
            det = v['ponto'] + (f' — {tamanho_legivel(livre)} disponíveis' if livre is not None else '')
            if v['fs'] in ('vfat', 'exfat', 'msdos'):
                det += ' — sem links: cada backup ocupa o espaço todo'
            it = QListWidgetItem(QIcon(simbolo('rede' if v['rede'] else 'disco', c['texto'], 28)),
                                 f'{v["nome"]}\n{det}')
            it.setData(Qt.UserRole, v['ponto'])
            self.lista.addItem(it)
            if os.path.realpath(v['ponto']) == os.path.realpath(atual or '/nenhum'):
                it.setSelected(True)
        self.vazio = Rotulo('Nenhum disco externo montado. Conecte um disco ou escolha outra pasta (por exemplo, '
                            'um compartilhamento do NAS).', 12, sub=True)
        self.vazio.setWordWrap(True)
        self.vazio.setVisible(self.lista.count() == 0)
        lay.addWidget(self.vazio)
        bots = QHBoxLayout()
        self.b_outra = QPushButton('Outra Pasta…')
        self.b_outra.clicked.connect(self.outra_pasta)
        bots.addWidget(self.b_outra)
        if atual:
            self.b_remover = QPushButton('Parar de Usar o Disco')
            self.b_remover.clicked.connect(self._remover)
            bots.addWidget(self.b_remover)
        bots.addStretch(1)
        cancelar = QPushButton('Cancelar')
        cancelar.clicked.connect(self.reject)
        self.b_usar = QPushButton('Usar Disco')
        self.b_usar.setDefault(True)
        self.b_usar.clicked.connect(self._usar)
        bots.addWidget(cancelar)
        bots.addWidget(self.b_usar)
        lay.addLayout(bots)
        self.lista.itemDoubleClicked.connect(lambda _i: self._usar())

    def _usar(self):
        it = self.lista.currentItem() or (self.lista.selectedItems() or [None])[0]
        if it:
            self.escolhido = it.data(Qt.UserRole)
            self.accept()

    def _remover(self):
        self.remover = True
        self.accept()

    def outra_pasta(self):
        p = QFileDialog.getExistingDirectory(self, 'Escolher pasta para os backups', '/media')
        if p:
            self.escolhido = p
            self.accept()


class DialogoOpcoes(QDialog):
    """Opções: itens que ficam fora dos backups."""

    def __init__(self, pai=None):
        super().__init__(pai)
        self.setWindowTitle(marca.texto('Opções {do:timemachine}'))
        self.resize(480, 400)
        self.cfg = ler_config()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.addWidget(Rotulo('Excluir estes itens dos backups:', 13, True))
        self.lista = QListWidget()
        self.lista.setSelectionMode(QAbstractItemView.ExtendedSelection)
        lay.addWidget(self.lista, 1)
        lin = QHBoxLayout()
        self.b_mais = QPushButton('+')
        self.b_menos = QPushButton('−')
        for b in (self.b_mais, self.b_menos):
            b.setFixedWidth(34)
            lin.addWidget(b)
        lin.addStretch(1)
        lay.addLayout(lin)
        nota = Rotulo('Ficam fora sempre: caches (~/.cache e dos navegadores), a Lixeira, arquivos .tmp e o '
                      'próprio disco de backup.', 11, sub=True)
        nota.setWordWrap(True)
        lay.addWidget(nota)
        fim = QHBoxLayout()
        fim.addStretch(1)
        self.b_ok = QPushButton('Concluído')
        self.b_ok.setDefault(True)
        fim.addWidget(self.b_ok)
        lay.addLayout(fim)
        self.b_mais.clicked.connect(self.adicionar)
        self.b_menos.clicked.connect(self.remover)
        self.b_ok.clicked.connect(self.salvar)
        self.preencher()

    def preencher(self):
        self.lista.clear()
        casa = origem()
        for e in self.cfg['exclusoes']:
            mostra = '~/' + os.path.relpath(e, casa) if e.startswith(casa + '/') else e
            it = QListWidgetItem(icone_arquivo(e, os.path.isdir(e)), mostra)
            it.setData(Qt.UserRole, e)
            self.lista.addItem(it)

    def adicionar(self, caminho=None):
        caminhos = [caminho] if caminho else []
        if not caminhos:
            p = QFileDialog.getExistingDirectory(self, 'Excluir dos backups', origem())
            caminhos = [p] if p else []
        for c in caminhos:
            c = os.path.realpath(c)
            if c not in self.cfg['exclusoes']:
                self.cfg['exclusoes'].append(c)
        self.preencher()

    def remover(self):
        tirar = {it.data(Qt.UserRole) for it in self.lista.selectedItems()}
        self.cfg['exclusoes'] = [e for e in self.cfg['exclusoes'] if e not in tirar]
        self.preencher()

    def salvar(self):
        cfg = ler_config()
        cfg['exclusoes'] = self.cfg['exclusoes']
        gravar_config(cfg)
        self.accept()


# ---------------------------------------------------------------- Ajustes ▸ Time Machine
class Preferencias(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(marca.nome('timemachine'))
        self.setWindowIcon(QIcon(icone_tm(128)))
        self.resize(720, 440)
        self.espaco_janela = None
        self._abrir_dialogo = None          # testes trocam os diálogos
        fundo = Fundo()
        self.setCentralWidget(fundo)
        raiz = QHBoxLayout(fundo)
        raiz.setContentsMargins(26, 24, 28, 20)
        raiz.setSpacing(26)

        esq = QVBoxLayout()
        self.icone = QLabel()
        self.icone.setPixmap(icone_tm(128))
        self.icone.setFixedSize(128, 128)
        esq.addWidget(self.icone, 0, Qt.AlignHCenter)
        t = Rotulo(marca.nome('timemachine'), 15, True)
        t.setAlignment(Qt.AlignCenter)
        esq.addWidget(t)
        esq.addSpacing(6)
        self.chave = Chave()
        esq.addWidget(self.chave, 0, Qt.AlignHCenter)
        esq.addStretch(1)
        raiz.addLayout(esq)

        dir_ = QVBoxLayout()
        dir_.setSpacing(6)
        topo = QHBoxLayout()
        info_disco = QVBoxLayout()
        self.r_disco = Rotulo('', 14, True)
        self.r_espaco = Rotulo('', 12, sub=True)
        info_disco.addWidget(self.r_disco)
        info_disco.addWidget(self.r_espaco)
        topo.addLayout(info_disco, 1)
        self.b_disco = QPushButton('Selecionar Disco de Backup…')
        topo.addWidget(self.b_disco, 0, Qt.AlignTop)
        dir_.addLayout(topo)
        dir_.addSpacing(8)
        dir_.addWidget(self._linha())
        dir_.addSpacing(6)
        self.valores = {}
        for chave, nome in (('antigo', 'Backup mais antigo:'), ('ultimo', 'Último backup:'),
                            ('proximo', 'Próximo backup:')):
            l = QHBoxLayout()
            r = Rotulo(nome, 12, sub=True)
            r.setFixedWidth(140)
            r.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            v = Rotulo('', 12)
            l.addWidget(r)
            l.addWidget(v, 1)
            dir_.addLayout(l)
            self.valores[chave] = v
        dir_.addSpacing(8)
        self.caixa_prog = QWidget()
        cp = QVBoxLayout(self.caixa_prog)
        cp.setContentsMargins(0, 0, 0, 0)
        cp.setSpacing(5)
        self.r_prog = Rotulo('', 12)
        self.barra = BarraProgresso()
        cp.addWidget(self.r_prog)
        cp.addWidget(self.barra)
        dir_.addWidget(self.caixa_prog)
        self.r_aviso = Rotulo('', 12, cor=LARANJA)
        self.r_aviso.setWordWrap(True)
        dir_.addWidget(self.r_aviso)
        dir_.addSpacing(4)
        dir_.addWidget(self._linha())
        dir_.addSpacing(4)
        self.c_auto = QCheckBox('Fazer Backup Automaticamente')
        dir_.addWidget(self.c_auto)
        nota = Rotulo(marca.texto('{O:timemachine} mantém:\n• Backups por hora das últimas 24 horas\n• Backups diários do último '
                      'mês\n• Backups semanais de todos os meses anteriores\nOs backups mais antigos são apagados '
                      'quando o disco fica cheio.'), 11, sub=True)
        nota.setWordWrap(True)
        dir_.addWidget(nota)
        dir_.addStretch(1)
        bots = QHBoxLayout()
        self.b_opcoes = QPushButton('Opções…')
        self.b_entrar = QPushButton(marca.texto('Entrar {no:timemachine}'))
        self.b_agora = QPushButton('Fazer Backup Agora')
        self.b_agora.setDefault(True)
        bots.addWidget(self.b_opcoes)
        bots.addStretch(1)
        bots.addWidget(self.b_entrar)
        bots.addWidget(self.b_agora)
        dir_.addLayout(bots)
        raiz.addLayout(dir_, 1)

        self.chave.alternado.connect(self.mudar_ativo)
        self.c_auto.toggled.connect(self.mudar_automatico)
        self.b_disco.clicked.connect(self.selecionar_disco)
        self.b_opcoes.clicked.connect(self.opcoes)
        self.b_entrar.clicked.connect(lambda: self.entrar())
        self.b_agora.clicked.connect(self.backup_agora_ou_parar)
        m = self.menuBar().addMenu('Arquivo')
        for nome, atalho, f in (('Fazer Backup Agora', 'Ctrl+B', self.backup_agora_ou_parar),
                                (marca.texto('Entrar {no:timemachine}'), 'Ctrl+E', lambda: self.entrar()),
                                ('Selecionar Disco de Backup…', '', self.selecionar_disco),
                                (None, None, None), ('Fechar', 'Ctrl+W', self.close)):
            if nome is None:
                m.addSeparator()
                continue
            a = QAction(nome, self)
            if atalho:
                a.setShortcut(QKeySequence(atalho))
            a.triggered.connect(f)
            m.addAction(a)
        a = QAction('Sair', self)
        a.setShortcut(QKeySequence('Ctrl+Q'))
        a.triggered.connect(QApplication.quit)
        self.addAction(a)
        self.t = QTimer(self)
        self.t.timeout.connect(self.atualizar)
        self.t.start(1000)
        self._ultimo_ciclo = 0
        self.atualizar(forcar=True)

    def _linha(self):
        f = QFrame()
        f.setFixedHeight(1)
        f.setFrameShape(QFrame.NoFrame)
        f.setAutoFillBackground(False)
        f.paintEvent = lambda e, f=f: QPainter(f).fillRect(f.rect(), cores()['borda'])
        return f

    # -- estado
    def atualizar(self, forcar=False):
        cfg = ler_config()
        self.cfg = cfg
        destino = cfg.get('destino', '')
        disp = destino_disponivel(destino)
        curso = backup_em_curso()
        agora = time.monotonic()
        if forcar or curso or agora - self._ultimo_ciclo > 5 or self.caixa_prog.isVisible():
            self._ultimo_ciclo = agora
            self._atualizar_info(cfg, destino, disp)
        self.chave.definir(cfg.get('ativo'))
        self.c_auto.blockSignals(True)
        self.c_auto.setChecked(bool(cfg.get('automatico')))
        self.c_auto.setEnabled(bool(destino) and bool(cfg.get('ativo')))
        self.c_auto.blockSignals(False)
        self.caixa_prog.setVisible(bool(curso))
        if curso:
            pct = int(curso.get('pct') or 0)
            if curso.get('fase') == 'preparando' or not curso.get('bytes'):
                self.r_prog.setText('Preparando backup…')
                self.barra.definir(0, True)
            else:
                rest = curso.get('restante', '')
                self.r_prog.setText(f'Fazendo backup: {pct}% — {tamanho_legivel(curso.get("bytes"))} copiados'
                                    + (f' — faltam {rest}' if rest and pct < 100 else ''))
                self.barra.definir(pct)
            self.b_agora.setText('Parar Backup')
        else:
            self.barra.definir(0)
            self.b_agora.setText('Fazer Backup Agora')
        self.b_agora.setEnabled(bool(curso) or disp)
        self.b_entrar.setEnabled(disp)

    def _atualizar_info(self, cfg, destino, disp):
        if not destino:
            self.r_disco.setText('Nenhum disco de backup')
            self.r_espaco.setText('Selecione um disco para começar a fazer backups')
            self.r_espaco.atualizar_cor(cores()['sub'])
            backups = []
        else:
            nome = os.path.basename(destino.rstrip('/')) or destino
            self.r_disco.setText(nome)
            if disp:
                livre, total = espaco(destino)
                self.r_espaco.setText(f'{tamanho_legivel(livre)} disponíveis de {tamanho_legivel(total)}')
                self.r_espaco.atualizar_cor(cores()['sub'])
            else:
                self.r_espaco.setText(INDISPONIVEL)
                self.r_espaco.atualizar_cor(LARANJA)
            backups = listar_backups(destino) if disp else []
        v = self.valores
        if destino and not disp:
            v['antigo'].setText('—')
            v['ultimo'].setText('—')
        else:
            v['antigo'].setText(data_legivel(backups[0][0]) if backups else 'Nenhum')
            v['ultimo'].setText(data_legivel(backups[-1][0]) if backups else 'Nenhum')
        prox = proximo_backup(cfg)
        if not cfg.get('ativo'):
            v['proximo'].setText(marca.nome('timemachine') + marca.flex('timemachine', ' desligado', ' desligada'))
        elif prox is None:
            v['proximo'].setText('Backup automático desativado' if destino else '—')
        else:
            v['proximo'].setText(data_legivel(prox) + ('' if disp else ', quando o disco estiver conectado'))
        e = ler_estado()
        aviso = ''
        if destino and not disp:
            aviso = INDISPONIVEL + '. Conecte o disco ou monte o compartilhamento para continuar os backups.'
        elif e.get('resultado') == 'erro' and not backup_em_curso():
            aviso = e.get('mensagem') or 'O último backup falhou'
        self.r_aviso.setText(aviso)
        self.r_aviso.setVisible(bool(aviso))

    # -- ações
    def mudar_ativo(self, ligado):
        cfg = ler_config()
        if ligado and not cfg.get('destino'):
            self.chave.definir(False)
            self.selecionar_disco()
            return
        cfg['ativo'] = bool(ligado)
        gravar_config(cfg)
        aplicar_timer(cfg)
        self.atualizar(forcar=True)

    def mudar_automatico(self, v):
        cfg = ler_config()
        cfg['automatico'] = bool(v)
        gravar_config(cfg)
        aplicar_timer(cfg)
        self.atualizar(forcar=True)

    def selecionar_disco(self):
        cfg = ler_config()
        d = (self._abrir_dialogo or DialogoDisco)(self, atual=cfg.get('destino', ''))
        if not d.exec_():
            return
        if d.remover:
            cfg['destino'] = ''
            cfg['ativo'] = False
        elif d.escolhido:
            destino = os.path.realpath(d.escolhido)
            try:
                preparar_destino(destino)
            except OSError as e:
                QMessageBox.warning(self, marca.nome('timemachine'), f'Não foi possível usar “{destino}” para backups.\n\n'
                                    f'{e.strerror or e}')
                return
            cfg['destino'] = destino
            cfg['ativo'] = True
        else:
            return
        gravar_config(cfg)
        aplicar_timer(cfg)
        self.atualizar(forcar=True)

    def opcoes(self):
        DialogoOpcoes(self).exec_()

    def backup_agora_ou_parar(self):
        curso = backup_em_curso()
        if curso:
            try:
                os.kill(int(curso['pid']), signal.SIGTERM)
            except (OSError, KeyError, ValueError):
                pass
            return
        if not destino_disponivel(ler_config().get('destino')):
            self.atualizar(forcar=True)
            return
        QProcess.startDetached(sys.executable, [os.path.abspath(__file__), '--backup-agora', '--manual'])
        gravar_estado(fase='preparando', pid=0, pct=0, bytes=0)
        self.caixa_prog.setVisible(True)
        self.r_prog.setText('Preparando backup…')
        self.barra.definir(0, True)
        self.b_agora.setText('Parar Backup')

    def entrar(self, pasta=None):
        if self.espaco_janela and self.espaco_janela.isVisible():
            self.espaco_janela.activateWindow()
            return self.espaco_janela
        self.espaco_janela = Espaco(pasta)
        self.espaco_janela.mostrar()
        return self.espaco_janela


# ---------------------------------------------------------------- o "espaço" do Time Machine
def fundo_estrelado(w, h, semente=1286):
    px = QPixmap(max(1, w), max(1, h))
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, 0, h)
    g.setColorAt(0, QColor(6, 8, 22))
    g.setColorAt(0.55, QColor(14, 16, 42))
    g.setColorAt(1, QColor(34, 22, 58))
    p.fillRect(0, 0, w, h, g)
    rnd = random.Random(semente)
    for cx, cy, r, cor in ((0.3, 0.25, 0.45, QColor(80, 60, 160, 50)), (0.75, 0.6, 0.5, QColor(40, 90, 170, 45)),
                           (0.5, 0.95, 0.6, QColor(140, 70, 150, 40))):
        rg = QRadialGradient(QPointF(w * cx, h * cy), max(w, h) * r)
        rg.setColorAt(0, cor)
        rg.setColorAt(1, QColor(cor.red(), cor.green(), cor.blue(), 0))
        p.fillRect(0, 0, w, h, rg)
    p.setPen(Qt.NoPen)
    for _ in range(int(w * h / 2600)):
        x, y = rnd.random() * w, rnd.random() * h
        r = rnd.choice((0.5, 0.6, 0.7, 0.8, 1.0, 1.0, 1.3, 1.6))
        a = rnd.randint(70, 255)
        p.setBrush(QColor(255, 255, rnd.randint(225, 255), a))
        p.drawEllipse(QPointF(x, y), r, r)
    for _ in range(14):                                     # algumas estrelas com brilho
        x, y = rnd.random() * w, rnd.random() * h * 0.8
        rg = QRadialGradient(QPointF(x, y), 7)
        rg.setColorAt(0, QColor(255, 255, 255, 200))
        rg.setColorAt(1, QColor(255, 255, 255, 0))
        p.setBrush(rg)
        p.drawEllipse(QPointF(x, y), 7, 7)
    p.end()
    return px


class BotaoRedondo(QWidget):
    clicado = pyqtSignal()

    def __init__(self, nome, dica, pai):
        super().__init__(pai)
        self.nome = nome
        self.setFixedSize(46, 46)
        self.setToolTip(dica)
        self.setCursor(Qt.PointingHandCursor)
        self.sobre = False

    def enterEvent(self, e):
        self.sobre = True
        self.update()

    def leaveEvent(self, e):
        self.sobre = False
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.3)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1))
        p.setBrush(QColor(255, 255, 255, 70 if self.sobre else 40))
        p.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))
        p.drawPixmap(11, 11, simbolo(self.nome, QColor(255, 255, 255), 24))

    def mouseReleaseEvent(self, e):
        if self.rect().contains(e.pos()) and self.isEnabled():
            self.clicado.emit()


class BotaoPilula(QWidget):
    clicado = pyqtSignal()

    def __init__(self, texto, pai, destaque=False):
        super().__init__(pai)
        self.texto, self.destaque = texto, destaque
        f = self.font()
        f.setPixelSize(14)
        self.setFont(f)
        self.setFixedSize(QFontMetrics(f).horizontalAdvance(texto) + 44, 34)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.isEnabled():
            p.setOpacity(0.4)
        p.setPen(QPen(QColor(255, 255, 255, 60), 1))
        p.setBrush(AZUL if self.destaque and self.isEnabled() else QColor(255, 255, 255, 46))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 17, 17)
        p.setPen(QColor(255, 255, 255))
        p.drawText(self.rect(), Qt.AlignCenter, self.texto)

    def mouseReleaseEvent(self, e):
        if self.rect().contains(e.pos()) and self.isEnabled():
            self.clicado.emit()


class LinhaTempo(QWidget):
    """As datas na borda direita: o mais antigo em cima, Agora embaixo."""
    escolhido = pyqtSignal(int)

    def __init__(self, pai):
        super().__init__(pai)
        self.datas = []                   # datetime ou None (= Agora)
        self.atual = 0
        self.sobre = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

    def definir(self, datas, atual):
        self.datas, self.atual = datas, atual
        self.update()

    def _y(self, i):
        n = len(self.datas)
        topo, base = 20, self.height() - 24
        return base if n <= 1 else topo + (base - topo) * i / (n - 1)

    def indice_em(self, y):
        if not self.datas:
            return -1
        return min(range(len(self.datas)), key=lambda i: abs(self._y(i) - y))

    def _rotulo(self, i):
        d = self.datas[i]
        return 'Agora' if d is None else data_curta(d)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w = self.width()
        f = QFont(self.font())
        f.setPixelSize(11)
        p.setFont(f)
        fm = QFontMetrics(f)
        ultimo_dia = None
        for i, d in enumerate(self.datas):
            y = self._y(i)
            dia = None if d is None else d.date()
            novo_dia = dia != ultimo_dia
            ultimo_dia = dia
            larg = 26 if i == self.atual else (18 if i == self.sobre else (14 if novo_dia else 9))
            cor = AZUL if i == self.atual else QColor(255, 255, 255, 235 if i == self.sobre else 165)
            p.setPen(QPen(cor, 2.5 if i == self.atual else 1.5, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(w - 10 - larg, y), QPointF(w - 10, y))
        for i in sorted({self.atual, self.sobre, len(self.datas) - 1} - {-1}):
            if i >= len(self.datas):
                continue
            y = self._y(i)
            t = self._rotulo(i)
            tw = fm.horizontalAdvance(t) + 16
            r = QRectF(w - 40 - tw, y - 10, tw, 20)
            p.setPen(Qt.NoPen)
            p.setBrush(AZUL if i == self.atual else QColor(255, 255, 255, 40))
            p.drawRoundedRect(r, 10, 10)
            p.setPen(QColor(255, 255, 255))
            p.drawText(r, Qt.AlignCenter, t)

    def mouseMoveEvent(self, e):
        i = self.indice_em(e.pos().y())
        if i != self.sobre:
            self.sobre = i
            self.update()

    def leaveEvent(self, e):
        self.sobre = -1
        self.update()

    def mouseReleaseEvent(self, e):
        i = self.indice_em(e.pos().y())
        if i >= 0:
            self.escolhido.emit(i)


class JanelaFrente(QWidget):
    """A janela da frente da pilha: a pasta como estava na data escolhida."""
    voltar = pyqtSignal()

    def __init__(self, pai):
        super().__init__(pai)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 46, 1, 10)
        self.arvore = QTreeWidget()
        self.arvore.setHeaderLabels(['Nome', 'Data de Modificação', 'Tamanho'])
        self.arvore.setRootIsDecorated(False)
        self.arvore.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.arvore.setIconSize(QSize(18, 18))
        self.arvore.setFrameShape(QFrame.NoFrame)
        self.arvore.setUniformRowHeights(True)
        self.arvore.setSortingEnabled(False)
        self.arvore.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.arvore.header().setStretchLastSection(False)
        self.arvore.setColumnWidth(1, 190)
        self.arvore.setColumnWidth(2, 90)
        self.arvore.viewport().setAutoFillBackground(False)
        lay.addWidget(self.arvore)
        self.vazio = QLabel(self)
        self.vazio.setAlignment(Qt.AlignCenter)
        self.vazio.hide()
        self.titulo = ''
        self.voltar_ativo = False
        self.aplicar_tema()

    def aplicar_tema(self):
        esc = tema_escuro()
        texto = '#ececf0' if esc else '#1c1c1e'
        sub = '#a0a0a6' if esc else '#6e6e74'
        alt = 'rgba(255,255,255,0.04)' if esc else 'rgba(0,0,0,0.035)'
        self.arvore.setAlternatingRowColors(True)
        self.arvore.setStyleSheet(
            f'QTreeWidget {{ background: transparent; color: {texto}; border: none; alternate-background-color: {alt};'
            f' selection-background-color: #0A84FF; selection-color: white; }}'
            f'QHeaderView {{ background: {"#26262a" if esc else "#fafafc"}; }}'
            f'QHeaderView::section {{ background: {"#26262a" if esc else "#fafafc"}; color: {sub}; border: none; padding: 4px 6px;'
            f' border-bottom: 1px solid {"rgba(255,255,255,0.1)" if esc else "rgba(0,0,0,0.1)"}; }}')
        pal = self.arvore.palette()
        pal.setColor(QPalette.Text, QColor(texto))
        pal.setColor(QPalette.Base, QColor(0, 0, 0, 0))
        pal.setColor(QPalette.AlternateBase, QColor(255, 255, 255, 10) if esc else QColor(0, 0, 0, 9))
        pal.setColor(QPalette.Highlight, AZUL)
        pal.setColor(QPalette.HighlightedText, QColor(255, 255, 255))
        self.arvore.setPalette(pal)
        self.vazio.setStyleSheet(f'color: {sub}; background: transparent; font-size: 15px;')

    def ret_voltar(self):
        return QRectF(84, 11, 26, 24)

    def resizeEvent(self, e):
        self.vazio.setGeometry(0, 80, self.width(), self.height() - 120)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        esc = tema_escuro()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        cam = QPainterPath()
        cam.addRoundedRect(r, 11, 11)
        p.fillPath(cam, QColor(38, 38, 42) if esc else QColor(250, 250, 252))
        p.save()
        p.setClipPath(cam)
        p.fillRect(QRectF(0, 0, self.width(), 46), QColor(52, 52, 56) if esc else QColor(236, 236, 238))
        p.setPen(QColor(0, 0, 0, 120) if esc else QColor(0, 0, 0, 30))
        p.drawLine(QPointF(0, 45.5), QPointF(self.width(), 45.5))
        p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 40) if esc else QColor(0, 0, 0, 50), 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(cam)
        for k, c in enumerate((QColor(255, 95, 87), QColor(254, 188, 46), QColor(40, 200, 64))):
            p.setPen(Qt.NoPen)
            p.setBrush(c if k else c)
            p.setOpacity(0.45)                                # botões inativos, como janela sem foco
            p.drawEllipse(QPointF(20 + k * 20, 23), 6, 6)
        p.setOpacity(1 if self.voltar_ativo else 0.3)
        p.drawPixmap(self.ret_voltar().topLeft() + QPointF(2, 1),
                     simbolo('voltar', QColor(236, 236, 240) if esc else QColor(60, 60, 66), 22))
        p.setOpacity(1)
        f = QFont(self.font())
        f.setPixelSize(13)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QColor(236, 236, 240) if esc else QColor(30, 30, 32))
        p.drawText(QRectF(120, 0, self.width() - 240, 46), Qt.AlignCenter,
                   QFontMetrics(f).elidedText(self.titulo, Qt.ElideMiddle, self.width() - 240))

    def mouseReleaseEvent(self, e):
        if self.ret_voltar().adjusted(-4, -4, 4, 4).contains(QPointF(e.pos())) and self.voltar_ativo:
            self.voltar.emit()


class Espaco(QWidget):
    """Entrar no Time Machine: navegar no tempo e restaurar."""

    def __init__(self, pasta=None, tela_cheia=True):
        super().__init__()
        self.setWindowTitle(marca.nome('timemachine'))
        self.setWindowIcon(QIcon(icone_tm(128)))
        self.tela_cheia = tela_cheia
        self.base = origem()
        p = os.path.realpath(pasta) if pasta else self.base
        if not os.path.isdir(p):
            p = os.path.dirname(p)
        rel = os.path.relpath(p, self.base)
        self.rel = '' if rel == '.' or rel.startswith('..') else rel
        self.fundo = None
        self.desl = 0.0
        self.restaurando = None
        self.restaurados = []
        cfg = ler_config()
        self.destino = cfg.get('destino', '')
        self.disponivel = destino_disponivel(self.destino)
        self.backups = listar_backups(self.destino) if self.disponivel else []
        self.entradas = [d for d, _c in self.backups] + [None]
        self.i = len(self.entradas) - 1

        self.frente = JanelaFrente(self)
        self.frente.arvore.itemActivated.connect(self.abrir_item)
        self.frente.arvore.itemSelectionChanged.connect(self.atualizar_botoes)
        self.frente.voltar.connect(self.subir)
        self.b_cima = BotaoRedondo('cima', 'Para trás no tempo (⌘↑)', self)
        self.b_baixo = BotaoRedondo('baixo', 'Para a frente no tempo (⌘↓)', self)
        self.b_cima.clicado.connect(lambda: self.ir(self.i - 1))
        self.b_baixo.clicado.connect(lambda: self.ir(self.i + 1))
        self.linha = LinhaTempo(self)
        self.linha.escolhido.connect(self.ir)
        self.b_cancelar = BotaoPilula('Cancelar', self)
        self.b_restaurar = BotaoPilula('Restaurar', self, destaque=True)
        self.b_cancelar.clicado.connect(self.close)
        self.b_restaurar.clicado.connect(self.restaurar)
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(260)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.valueChanged.connect(self._anim)
        for seq, f in (('Esc', self.close), ('Ctrl+Up', lambda: self.ir(self.i - 1)),
                       ('Ctrl+Down', lambda: self.ir(self.i + 1)), ('Backspace', self.subir),
                       # ⌘↑/⌘↓ chegam do keyd como Ctrl+Home/Ctrl+End
                       ('Ctrl+Home', lambda: self.ir(self.i - 1)), ('Ctrl+End', lambda: self.ir(self.i + 1)),
                       ('Alt+Up', self.subir), ('Ctrl+W', self.close)):
            QShortcut(QKeySequence(seq), self, f)
        self.carregar()

    # -- estado
    def pasta_atual(self):
        if self.entradas[self.i] is None:
            raiz = self.base
        else:
            raiz = self.backups[self.i][1]
        return os.path.join(raiz, self.rel) if self.rel else raiz

    def ir(self, i):
        i = max(0, min(len(self.entradas) - 1, i))
        if i == self.i:
            return
        sentido = 1 if i < self.i else -1
        self.i = i
        self.carregar()
        self.anim.stop()
        self.anim.setStartValue(float(sentido))
        self.anim.setEndValue(0.0)
        self.anim.start()

    def _anim(self, v):
        self.desl = float(v)
        self.update()

    def subir(self):
        if self.rel:
            self.rel = os.path.dirname(self.rel)
            self.carregar()

    def abrir_item(self, it, _col=0):
        if it.data(0, Qt.UserRole + 1):
            nome = it.data(0, Qt.UserRole)
            self.rel = os.path.join(self.rel, nome) if self.rel else nome
            self.carregar()

    def carregar(self):
        a = self.frente.arvore
        a.clear()
        pasta = self.pasta_atual()
        nome = os.path.basename(self.rel) if self.rel else os.path.basename(self.base)
        self.frente.titulo = nome
        self.frente.voltar_ativo = bool(self.rel)
        d = self.entradas[self.i]
        itens = []
        try:
            if not self.disponivel:
                raise FileNotFoundError(pasta)
            with os.scandir(pasta) as it:
                for e in it:
                    if e.name.startswith('.'):
                        continue
                    try:
                        st = e.stat(follow_symlinks=False)
                        e_pasta = e.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    itens.append((not e_pasta, e.name.lower(), e.name, e_pasta, st))
            existe = True
        except OSError:
            existe = False
        itens.sort()
        for _o, _k, n, e_pasta, st in itens:
            mod = datetime.fromtimestamp(st.st_mtime)
            w = QTreeWidgetItem([n, data_legivel(mod), '—' if e_pasta else tamanho_legivel(st.st_size)])
            w.setIcon(0, icone_arquivo(os.path.join(pasta, n), e_pasta))
            w.setData(0, Qt.UserRole, n)
            w.setData(0, Qt.UserRole + 1, e_pasta)
            w.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
            a.addTopLevelItem(w)
        if not self.disponivel:
            self.frente.vazio.setText(INDISPONIVEL + '\nConecte o disco de backup e tente de novo.'
                                      if self.destino else 'Nenhum disco de backup selecionado.')
        elif not existe:
            self.frente.vazio.setText(f'Esta pasta não existia em {data_curta(d)}.' if d else 'Pasta não encontrada.')
        elif not itens:
            self.frente.vazio.setText('Pasta vazia')
        self.frente.vazio.setVisible(not self.disponivel or not existe or not itens)
        self.linha.definir(self.entradas, self.i)
        self.frente.update()
        self.atualizar_botoes()
        self.update()

    def selecionados(self):
        return [it.data(0, Qt.UserRole) for it in self.frente.arvore.selectedItems()]

    def atualizar_botoes(self):
        self.b_cima.setEnabled(self.i > 0)
        self.b_baixo.setEnabled(self.i < len(self.entradas) - 1)
        self.b_restaurar.setEnabled(self.entradas[self.i] is not None and bool(self.selecionados())
                                    and self.restaurando is None)

    def texto_data(self):
        d = self.entradas[self.i]
        return 'Hoje (Agora)' if d is None else data_legivel(d)

    # -- restaurar
    def restaurar(self):
        if self.entradas[self.i] is None or self.restaurando is not None:
            return
        nomes = self.selecionados()
        if not nomes:
            return
        snap = self.pasta_atual()
        alvo = os.path.join(self.base, self.rel) if self.rel else self.base
        estado = {'feito': False, 'erro': None, 'res': []}

        def trabalho():
            try:
                estado['res'] = restaurar_itens(snap, alvo, nomes)
            except OSError as e:
                estado['erro'] = str(e)
            estado['feito'] = True
        self.restaurando = threading.Thread(target=trabalho, daemon=True)
        self.restaurando.start()
        self.atualizar_botoes()
        self.update()
        t = QTimer(self)

        def conferir():
            if not estado['feito']:
                return
            t.stop()
            self.restaurando = None
            self.restaurados = estado['res']
            if estado['erro']:
                QMessageBox.warning(self, marca.nome('timemachine'), f'Não foi possível restaurar:\n{estado["erro"]}')
                self.atualizar_botoes()
                return
            self.close()
        t.timeout.connect(conferir)
        t.start(50)

    # -- aparência
    def mostrar(self):
        if self.tela_cheia:
            self.showFullScreen()
        else:
            self.show()
        focar(self)
        self.frente.arvore.setFocus()

    def resizeEvent(self, e):
        w, h = self.width(), self.height()
        self.fundo = fundo_estrelado(w, h)
        fw, fh = int(min(980, w * 0.6)), int(min(640, h * 0.6))
        fx, fy = int((w - fw) / 2 - 30), int(h * 0.27)
        self.frente.setGeometry(fx, fy, fw, fh)
        self.b_cima.move(fx + fw + 34, fy + fh // 2 - 54)
        self.b_baixo.move(fx + fw + 34, fy + fh // 2 + 8)
        self.linha.setGeometry(w - 260, int(h * 0.08), 250, int(h * 0.84))
        y = h - 64
        self.b_cancelar.move(int(w / 2 - 30 - 170 - self.b_cancelar.width() / 2), y)
        self.b_restaurar.move(int(w / 2 - 30 + 170 - self.b_restaurar.width() / 2), y)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self.fundo:
            p.drawPixmap(0, 0, self.fundo)
        g = self.frente.geometry()
        n_atras = min(9, self.i + (1 if self.desl > 0 else 0))
        vx, vy = g.center().x(), self.height() * 0.04         # ponto de fuga
        esc = tema_escuro()
        for k in range(n_atras, 0, -1):
            kk = k + self.desl
            if kk <= 0.05:
                continue
            s = 0.9 ** kk
            cw, ch = g.width() * s, g.height() * s
            cy = vy + (g.top() - vy) * 0.84 ** kk
            r = QRectF(vx - cw / 2, cy, cw, ch)
            alfa = max(0.0, 1 - kk * 0.085)
            p.setOpacity(alfa)
            cam = QPainterPath()
            cam.addRoundedRect(r, 11 * s, 11 * s)
            p.fillPath(cam, QColor(44, 44, 48) if esc else QColor(240, 240, 243))
            p.fillRect(QRectF(r.left() + 1, r.top() + 1, r.width() - 2, 46 * s),
                       QColor(56, 56, 60) if esc else QColor(228, 228, 231))
            p.setPen(QPen(QColor(255, 255, 255, 50) if esc else QColor(0, 0, 0, 60), 1))
            p.setBrush(Qt.NoBrush)
            p.drawPath(cam)
        p.setOpacity(1)
        f = QFont(self.font())
        f.setPixelSize(15)
        f.setBold(True)
        p.setFont(f)
        texto = 'Restaurando…' if self.restaurando is not None else self.texto_data()
        tw = QFontMetrics(f).horizontalAdvance(texto) + 36
        r = QRectF(self.width() / 2 - 30 - tw / 2, self.height() - 64, tw, 34)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 110))
        p.drawRoundedRect(r, 17, 17)
        p.setPen(QColor(255, 255, 255))
        p.drawText(r, Qt.AlignCenter, texto)
        f.setPixelSize(13)
        f.setBold(False)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255, 150))
        p.drawText(QRectF(0, 18, self.width(), 24), Qt.AlignCenter, marca.nome('timemachine'))


# ---------------------------------------------------------------- linha de comando
def backup_cli(manual=False):
    cfg = ler_config()
    if not manual and not (cfg.get('ativo') and cfg.get('automatico')):
        print(marca.nome('timemachine') + marca.flex('timemachine', ' desligado', ' desligada') + ': nada a fazer.')
        return 0
    try:
        os.nice(19)
    except OSError:
        pass
    pedido = {'parar': False}

    def sinal(_s, _f):
        pedido['parar'] = True
    signal.signal(signal.SIGTERM, sinal)
    signal.signal(signal.SIGINT, sinal)
    res, msg = fazer_backup(parar=lambda: pedido['parar'], log=lambda m: print(m, flush=True))
    if res == 'indisponivel':
        print(f'{INDISPONIVEL}: backup ignorado.')
        return 0
    if res == 'ocupado':
        print(msg)
        return 0
    return 0 if res in ('ok', 'cancelado') else 1


def main():
    if '--version' in sys.argv:
        print(f'macbook-timemachine {__version__}')
        return 0
    if '--backup-agora' in sys.argv:
        return backup_cli('--manual' in sys.argv)
    for k, v in (('XDG_CURRENT_DESKTOP', 'KDE'), ('KDE_FULL_SESSION', 'true'), ('KDE_SESSION_VERSION', '5')):
        os.environ.setdefault(k, v)          # tema de ícones e cores do KDE mesmo se aberto fora da sessão
    from PyQt5.QtNetwork import QLocalServer, QLocalSocket
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    restaurar = '--restaurar' in sys.argv
    pedido = ('restaurar:' + (os.path.abspath(args[0]) if args else '')) if restaurar else 'mostrar'
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    app = QApplication(sys.argv)
    __import__('importlib.util').util.find_spec('macmenu') and __import__('macmenu').instalar(app)  # menu de texto do Mac
    app.setApplicationName(marca.nome('timemachine'))
    app.setDesktopFileName('macbook-timemachine')
    app.setWindowIcon(QIcon(icone_tm(128)))
    s = QLocalSocket()
    s.connectToServer(SERVIDOR)
    if s.waitForConnected(300):                 # já aberto: pede para mostrar e sai
        s.write(pedido.encode())
        s.flush()
        s.waitForBytesWritten(500)
        return 0
    QLocalServer.removeServer(SERVIDOR)
    srv = QLocalServer()
    srv.listen(SERVIDOR)
    estado = {'pref': None, 'espaco': None}

    def mostrar_pref():
        if estado['pref'] is None:
            estado['pref'] = Preferencias()
        j = estado['pref']
        j.show()
        j.raise_()
        j.activateWindow()
        focar(j)

    def abrir_espaco(pasta):
        if estado['pref'] is not None:
            estado['espaco'] = estado['pref'].entrar(pasta or None)
            return
        e = estado['espaco']
        if e is not None and e.isVisible():
            e.activateWindow()
            return
        estado['espaco'] = Espaco(pasta or None)
        estado['espaco'].mostrar()

    def tratar(msg):
        msg = bytes(msg).decode('utf-8', 'replace')
        if msg.startswith('restaurar:'):
            abrir_espaco(msg[len('restaurar:'):])
        else:
            mostrar_pref()

    def nova():
        con = srv.nextPendingConnection()
        con.readyRead.connect(lambda: tratar(con.readAll()))
    srv.newConnection.connect(nova)
    tratar(pedido.encode())
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
