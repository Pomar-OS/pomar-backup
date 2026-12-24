#!/usr/bin/env python3
"""Testes do Time Machine, sem tela, com origem, destino, configuração e systemctl falsos numa pasta temporária.
Nunca toca na pasta pessoal real, em discos reais nem no timer real.
Uso: python3 teste_timemachine.py [caminho/do/timemachine.py]     SO=trecho filtra os casos."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

BASE = Path(tempfile.mkdtemp(prefix='teste-timemachine-'))
ORIGEM = BASE / 'casa'
DESTINO = BASE / 'disco'
CONFIG = BASE / 'config' / 'config.json'
LOG_SYSTEMCTL = BASE / 'systemctl.log'
FALSO_SYSTEMCTL = BASE / 'systemctl'
os.environ.update({
    'QT_QPA_PLATFORM': 'offscreen', 'MACBOOK_TM_ORIGEM': str(ORIGEM), 'MACBOOK_TM_CONFIG': str(CONFIG),
    'MACBOOK_TM_SYSTEMCTL': str(FALSO_SYSTEMCTL), 'MACBOOK_TM_MAQUINA': 'macteste', 'MACBOOK_TM_SEM_KIO': '1',
    'XDG_CONFIG_HOME': str(BASE / 'xdg'), 'HOME': str(ORIGEM)})
TM = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name('timemachine.py')).resolve()
casos = []


def caso(f):
    casos.append(f)
    return f


def main():
    from PyQt5.QtCore import QEvent, QPoint, Qt
    from PyQt5.QtGui import QMouseEvent
    from PyQt5.QtWidgets import QApplication
    app = QApplication(sys.argv)
    spec = spec_from_file_location('timemachine', TM, loader=SourceFileLoader('timemachine', str(TM)))
    tm = module_from_spec(spec)
    spec.loader.exec_module(tm)
    tm.tema_escuro = lambda: True
    FALSO_SYSTEMCTL.write_text(f'#!/bin/sh\necho "$@" >> {LOG_SYSTEMCTL}\n')
    FALSO_SYSTEMCTL.chmod(0o755)

    def esperar(cond, t=3.0):
        fim = time.time() + t
        while time.time() < fim:
            app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        return bool(cond())

    def clicar(w, pos=None):
        pos = pos or w.rect().center()
        for tipo in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            app.sendEvent(w, QMouseEvent(tipo, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        app.processEvents()

    def nova_origem():
        if (ORIGEM / 'Somente leitura').exists():
            (ORIGEM / 'Somente leitura').chmod(0o755)
        shutil.rmtree(ORIGEM, ignore_errors=True)
        (ORIGEM / 'Documentos' / 'Projetos').mkdir(parents=True)
        (ORIGEM / 'Documentos' / 'carta.txt').write_text('versão 1')
        (ORIGEM / 'Documentos' / 'Projetos' / 'plano.md').write_text('# plano')
        (ORIGEM / 'grande.bin').write_bytes(os.urandom(300_000))
        (ORIGEM / '.cache' / 'chrome').mkdir(parents=True)
        (ORIGEM / '.cache' / 'chrome' / 'lixo').write_text('cache')
        (ORIGEM / '.local' / 'share' / 'Trash' / 'files').mkdir(parents=True)
        (ORIGEM / '.local' / 'share' / 'Trash' / 'files' / 'velho.txt').write_text('lixeira')
        (ORIGEM / 'snap' / 'firefox' / 'common' / '.cache').mkdir(parents=True)
        (ORIGEM / 'snap' / 'firefox' / 'common' / '.cache' / 'x').write_text('x')
        (ORIGEM / 'rascunho.tmp').write_text('tmp')
        (ORIGEM / 'Somente leitura').mkdir()
        (ORIGEM / 'Somente leitura' / 'f.txt').write_text('ro')
        (ORIGEM / 'Somente leitura').chmod(0o555)

    def novo_destino(extra=None):
        for p in (DESTINO, CONFIG.parent):
            if p.exists():
                for raiz, dirs, _f in os.walk(p):
                    for d in dirs:
                        os.chmod(os.path.join(raiz, d), 0o755)
            shutil.rmtree(p, ignore_errors=True)
        DESTINO.mkdir()
        tm.preparar_destino(str(DESTINO))
        cfg = {'destino': str(DESTINO), 'ativo': True, 'automatico': True, 'exclusoes': []}
        cfg.update(extra or {})
        tm.gravar_config(cfg)

    def pasta_maquina():
        return DESTINO / 'Backups.backupdb' / 'macteste'

    def nomes_backups():
        return sorted(n for n in os.listdir(pasta_maquina()) if tm.RE_BACKUP.match(n))

    # ------------------------------------------------------------ lógica pura
    @caso
    def retencao_hora_dia_semana():
        agora = datetime(2026, 12, 23, 15, 30)
        datas = []
        for h in range(0, 24 * 60):                                    # um backup por hora em 60 dias
            datas.append(agora - timedelta(hours=h, minutes=10))
        apagar = set(tm.backups_a_apagar(datas, agora))
        fica = sorted(set(datas) - apagar)
        ult24 = [d for d in fica if agora - d < timedelta(hours=24)]
        assert len(ult24) == 24, f'últimas 24 h: {len(ult24)}'
        dias = [d for d in fica if timedelta(hours=24) <= agora - d < timedelta(days=30)]
        assert len({d.date() for d in dias}) == len(dias), 'mais de um por dia no último mês'
        assert 28 <= len(dias) <= 31, f'dias: {len(dias)}'
        semanas = [d for d in fica if agora - d >= timedelta(days=30)]
        chaves = [d.isocalendar()[:2] for d in semanas]
        assert len(set(chaves)) == len(chaves) and 4 <= len(semanas) <= 6, f'semanas: {len(semanas)}'
        assert max(datas) in fica
        assert tm.backups_a_apagar([], agora) == []
        assert tm.backups_a_apagar([agora - timedelta(days=400)], agora) == [], 'apagou o único backup'
        # estável: aplicar de novo não apaga mais nada
        assert tm.backups_a_apagar(fica, agora) == []

    @caso
    def espaco_apaga_o_mais_antigo():
        d = [datetime(2026, 1, 1), datetime(2026, 6, 1), datetime(2026, 12, 1)]
        assert tm.antigo_para_liberar(d, 10, 100) == datetime(2026, 1, 1)
        assert tm.antigo_para_liberar(d, 100, 100) is None
        assert tm.antigo_para_liberar(d[-1:], 0, 100) is None, 'apagaria o único backup'
        assert tm.antigo_para_liberar(d, None, 100) is None
        assert tm.espaco_minimo(1000 * tm.GiB) == 50 * tm.GiB
        assert tm.espaco_minimo(4 * tm.GiB) == tm.GiB

    @caso
    def exclusoes_padrao_destino_e_usuario():
        ORIGEM.mkdir(exist_ok=True)
        (ORIGEM / 'Vídeos [brutos]').mkdir(exist_ok=True)
        (ORIGEM / 'Backup TM').mkdir(exist_ok=True)
        base = str(ORIGEM.resolve())
        r = tm.regras_exclusao(base, str(ORIGEM / 'Backup TM'), [str(ORIGEM / 'Vídeos [brutos]'), '/etc'])
        for x in ('/.cache/', '/.local/share/Trash/', '/snap/*/common/.cache/', '*.tmp', '/Backup TM/'):
            assert x in r, x
        assert any('GPUCache' in x for x in r), 'cache do Chrome'
        assert '/Vídeos \\[brutos]/' in r, r[-3:]
        assert not any(x.startswith('/etc') for x in r), 'exclusão fora da origem'
        assert '/Backups.backupdb/' in tm.regras_exclusao(base, base)
        assert not any('disco' in x for x in tm.regras_exclusao(base, str(DESTINO))), 'destino fora não entra'

    @caso
    def progresso_do_rsync():
        p = tm.ler_progresso('     12,345,678  45%   10.50MB/s    0:01:23 (xfr#120, to-chk=380/1000)')
        assert p == {'bytes': 12345678, 'pct': 45, 'velocidade': '10.50MB/s', 'restante': '0:01:23',
                     'arquivos': 1000, 'verificados': 620}, p
        p = tm.ler_progresso('  0   0%    0.00kB/s    0:00:00')
        assert p and p['pct'] == 0
        assert tm.ler_progresso('sending incremental file list') is None
        assert tm.ler_progresso('rsync: [sender] send_files failed') is None

    @caso
    def volumes_externos_sem_sda2_sda3():
        lsblk = json.dumps({'blockdevices': [
            {'name': 'sda', 'type': 'disk', 'tran': 'sata', 'rm': False, 'hotplug': False, 'children': [
                {'name': 'sda1', 'path': '/dev/sda1', 'mountpoint': '/boot/efi', 'fstype': 'vfat'},
                {'name': 'sda2', 'path': '/dev/sda2', 'mountpoint': '/media/maria/Macintosh HD', 'fstype': 'hfsplus'},
                {'name': 'sda3', 'path': '/dev/sda3', 'mountpoint': '/media/maria/Recovery HD', 'fstype': 'hfsplus'},
                {'name': 'sda4', 'path': '/dev/sda4', 'children': [
                    {'name': 'vg0-root', 'mountpoint': '/', 'fstype': 'ext4'}]}]},
            {'name': 'sdb', 'type': 'disk', 'tran': 'usb', 'rm': True, 'hotplug': True, 'children': [
                {'name': 'sdb1', 'path': '/dev/sdb1', 'label': 'Backup', 'fstype': 'ext4',
                 'mountpoints': ['/media/maria/Backup']},
                {'name': 'sdb2', 'path': '/dev/sdb2', 'fstype': 'swap', 'mountpoint': '[SWAP]'}]}]})
        findmnt = json.dumps({'filesystems': [{'target': '/mnt/nas', 'source': '//nas/backup', 'fstype': 'cifs'}]})
        v = tm.listar_volumes(lsblk, findmnt)
        pontos = [x['ponto'] for x in v]
        assert pontos == ['/media/maria/Backup', '/mnt/nas'], pontos
        assert v[0]['nome'] == 'Backup' and v[0]['fs'] == 'ext4' and not v[0]['rede'] and v[1]['rede']
        assert tm.listar_volumes('lixo', '') == []

    # ------------------------------------------------------------ motor de backup (rsync de verdade, em /tmp)
    @caso
    def backup_cria_pasta_datada_e_exclui():
        nova_origem()
        novo_destino()
        t0 = datetime(2026, 12, 23, 10, 0, 0)
        pr = []
        res, _m = tm.fazer_backup(progresso=pr.append, agora=t0)
        assert res == 'ok', (res, _m, tm.ler_estado())
        assert nomes_backups() == ['2026-12-23-100000']
        s = pasta_maquina() / '2026-12-23-100000'
        assert (s / 'Documentos' / 'carta.txt').read_text() == 'versão 1'
        assert (s / 'Somente leitura' / 'f.txt').exists()
        for fora in ('.cache', '.local/share/Trash', 'snap/firefox/common/.cache', 'rascunho.tmp'):
            assert not (s / fora).exists(), f'{fora} entrou no backup'
        assert os.readlink(pasta_maquina() / 'Mais Recente') == '2026-12-23-100000'
        assert not (pasta_maquina() / '.em-andamento').exists()
        assert pr and pr[-1]['pct'] == 100, pr[-1:] or 'sem progresso'
        e = tm.ler_estado()
        assert e.get('resultado') == 'ok' and not e.get('fase'), e

    @caso
    def segundo_backup_usa_links_fisicos():
        t1 = datetime(2026, 12, 23, 11, 0, 0)
        (ORIGEM / 'Documentos' / 'carta.txt').write_text('versão 2')      # mesmo tamanho: muda só a data
        os.utime(ORIGEM / 'Documentos' / 'carta.txt', (time.time() + 60, time.time() + 60))
        res, _m = tm.fazer_backup(agora=t1)
        assert res == 'ok', res
        a = pasta_maquina() / '2026-12-23-100000'
        b = pasta_maquina() / '2026-12-23-110000'
        assert (a / 'grande.bin').stat().st_ino == (b / 'grande.bin').stat().st_ino, 'grande.bin foi copiado de novo'
        assert (b / 'grande.bin').stat().st_nlink == 2
        assert (a / 'Documentos' / 'carta.txt').read_text() == 'versão 1'
        assert (b / 'Documentos' / 'carta.txt').read_text() == 'versão 2'
        assert os.readlink(pasta_maquina() / 'Mais Recente') == '2026-12-23-110000'

    @caso
    def exclusao_do_usuario_respeitada():
        (ORIGEM / 'Máquinas Virtuais').mkdir(exist_ok=True)
        (ORIGEM / 'Máquinas Virtuais' / 'disco.vdi').write_text('vm')
        cfg = tm.ler_config()
        cfg['exclusoes'] = [str(ORIGEM / 'Máquinas Virtuais')]
        tm.gravar_config(cfg)
        res, _m = tm.fazer_backup(agora=datetime(2026, 12, 23, 12, 0, 0))
        assert res == 'ok', res
        assert not (pasta_maquina() / '2026-12-23-120000' / 'Máquinas Virtuais').exists()
        assert (pasta_maquina() / '2026-12-23-120000' / 'Documentos').exists()
        cfg['exclusoes'] = []
        tm.gravar_config(cfg)

    @caso
    def disco_indisponivel_ignora_backup():
        cfg = tm.ler_config()
        cfg['destino'] = str(BASE / 'nao-montado')
        tm.gravar_config(cfg)
        (BASE / 'nao-montado').mkdir(exist_ok=True)                 # ponto de montagem vazio: não é o nosso disco
        res, msg = tm.fazer_backup()
        assert res == 'indisponivel' and msg == 'Disco de backup indisponível', (res, msg)
        assert os.listdir(BASE / 'nao-montado') == [], 'escreveu no ponto de montagem vazio'
        assert tm.ler_estado().get('mensagem') == 'Disco de backup indisponível'
        cfg['destino'] = str(DESTINO)
        tm.gravar_config(cfg)

    @caso
    def falha_deixa_em_andamento_e_retoma():
        falso = BASE / 'rsync-falha'
        falso.write_text('#!/bin/sh\nfor a; do d="$a"; done\nmkdir -p "$d" && echo parcial > "$d/parcial"\n'
                         'echo "rsync error: some error" >&2\nexit 12\n')
        falso.chmod(0o755)
        antes = nomes_backups()
        os.environ['MACBOOK_TM_RSYNC'] = str(falso)
        try:
            res, msg = tm.fazer_backup(agora=datetime(2026, 12, 23, 13, 0, 0))
        finally:
            del os.environ['MACBOOK_TM_RSYNC']
        assert res == 'erro' and 'rsync error' in msg, (res, msg)
        assert nomes_backups() == antes, 'backup incompleto ganhou nome'
        assert (pasta_maquina() / '.em-andamento' / 'parcial').exists()
        assert os.readlink(pasta_maquina() / 'Mais Recente') == antes[-1]
        res, _m = tm.fazer_backup(agora=datetime(2026, 12, 23, 13, 0, 0))
        assert res == 'ok' and '2026-12-23-130000' in nomes_backups()
        assert not (pasta_maquina() / '2026-12-23-130000' / 'parcial').exists(), 'resto da falha ficou'
        assert not (pasta_maquina() / '.em-andamento').exists()

    @caso
    def disco_cheio_apaga_antigos_e_retenta():
        n0 = nomes_backups()
        marca = BASE / 'ja-falhou'
        falso = BASE / 'rsync-cheio'
        falso.write_text(f'#!/bin/sh\nif [ ! -e {marca} ]; then touch {marca}; '
                         'echo "rsync: write failed: No space left on device (28)"; exit 11; fi\nexec rsync "$@"\n')
        falso.chmod(0o755)
        os.environ['MACBOOK_TM_RSYNC'] = str(falso)
        try:
            res, _m = tm.fazer_backup(agora=datetime(2026, 12, 23, 14, 0, 0))
        finally:
            del os.environ['MACBOOK_TM_RSYNC']
        n1 = nomes_backups()
        assert res == 'ok', res
        assert n0[0] not in n1, 'não apagou o mais antigo'
        assert '2026-12-23-140000' in n1 and len(n1) == len(n0)
        # pouco espaço medido: apaga até sobrar só o mais recente
        res, _m = tm.fazer_backup(agora=datetime(2026, 12, 23, 15, 0, 0), medir_espaco=lambda d: (1, 100 * tm.GiB))
        assert res == 'ok' and nomes_backups() == ['2026-12-23-150000'], nomes_backups()

    @caso
    def retencao_aplicada_no_disco():
        novo_destino()
        base = pasta_maquina()
        agora = datetime.now().replace(microsecond=0)
        for h in (30, 29, 28, 27, 26):                      # vários backups de anteontem/ontem fora das 24 h
            d = agora - timedelta(hours=h)
            (base / d.strftime(tm.FORMATO)).mkdir()
        mesmo_dia = {}
        for h in (30, 29, 28, 27, 26):
            d = agora - timedelta(hours=h)
            mesmo_dia.setdefault(d.date(), []).append(d)
        (base / (agora - timedelta(hours=27)).strftime(tm.FORMATO) / 'ro').mkdir(mode=0o555)
        res, _m = tm.fazer_backup(agora=agora)
        assert res == 'ok', res
        fica = nomes_backups()
        assert len(fica) == len(mesmo_dia) + 1, fica
        for dia, ds in mesmo_dia.items():
            assert max(ds).strftime(tm.FORMATO) in fica, f'{dia}: não ficou o mais recente do dia'
        assert not [n for n in os.listdir(base) if n.startswith('.apagando')]

    # ------------------------------------------------------------ restauração
    @caso
    def restaurar_mantem_ambos_com_original():
        snap = BASE / 'snap-r'
        alvo = BASE / 'alvo-r'
        for p in (snap, alvo):
            shutil.rmtree(p, ignore_errors=True)
        (snap / 'Fotos').mkdir(parents=True)
        (snap / 'Fotos' / 'a.jpg').write_text('foto')
        (snap / 'nota.txt').write_text('antiga')
        (snap / 'nova.txt').write_text('só no backup')
        alvo.mkdir()
        (alvo / 'nota.txt').write_text('atual')
        (alvo / 'nota (original).txt').write_text('outra')
        (alvo / 'Fotos').mkdir()
        res = tm.restaurar_itens(str(snap), str(alvo), ['nota.txt', 'Fotos', 'nova.txt', 'sumiu.txt'])
        assert (alvo / 'nota.txt').read_text() == 'antiga'
        assert (alvo / 'nota (original 2).txt').read_text() == 'atual', os.listdir(alvo)
        assert (alvo / 'nota (original).txt').read_text() == 'outra'
        assert (alvo / 'Fotos' / 'a.jpg').read_text() == 'foto' and (alvo / 'Fotos (original)').is_dir()
        assert (alvo / 'nova.txt').read_text() == 'só no backup'
        assert dict(res) == {'nota.txt': 'nota (original 2).txt', 'Fotos': 'Fotos (original)', 'nova.txt': None}

    @caso
    def espaco_navega_no_tempo_e_pastas():
        nova_origem()
        novo_destino()
        tm.fazer_backup(agora=datetime(2026, 12, 20, 9, 0, 0))
        (ORIGEM / 'Documentos' / 'carta.txt').write_text('versão nova')
        (ORIGEM / 'Documentos' / 'Recente').mkdir()
        tm.fazer_backup(agora=datetime(2026, 12, 22, 9, 0, 0))
        shutil.rmtree(ORIGEM / 'Documentos' / 'Recente')
        e = tm.Espaco(str(ORIGEM / 'Documentos'), tela_cheia=False)
        e.resize(1280, 800)
        e.mostrar()
        esperar(e.isVisible, 1)
        nomes = lambda: [e.frente.arvore.topLevelItem(i).text(0) for i in range(e.frente.arvore.topLevelItemCount())]
        assert e.entradas[-1] is None and e.i == 2 and e.texto_data() == 'Hoje (Agora)'
        assert nomes() == ['Projetos', 'carta.txt'], nomes()
        assert not e.b_restaurar.isEnabled(), 'Restaurar ativo em Agora'
        clicar(e.b_cima)
        assert e.i == 1 and nomes() == ['Projetos', 'Recente', 'carta.txt'], nomes()
        e.linha.resize(250, 600)
        alvo_y = int(e.linha._y(0))
        clicar(e.linha, QPoint(240, alvo_y))
        assert e.i == 0 and nomes() == ['Projetos', 'carta.txt'], (e.i, nomes())
        assert not e.b_cima.isEnabled()
        e.abrir_item(e.frente.arvore.topLevelItem(0))
        assert e.rel == os.path.join('Documentos', 'Projetos') and nomes() == ['plano.md'], (e.rel, nomes())
        assert e.frente.voltar_ativo
        clicar(e.frente, e.frente.ret_voltar().center().toPoint())
        assert e.rel == 'Documentos', e.rel
        e.ir(1)
        e.abrir_item(e.frente.arvore.topLevelItem(1))                  # Recente (só no backup de 22/12)
        e.ir(0)
        assert e.frente.vazio.isVisible() and 'não existia' in e.frente.vazio.text(), e.frente.vazio.text()
        assert e.frente.vazio.text().endswith('20 de dez, 09:00.') or '20 de dez' in e.frente.vazio.text()
        e.close()

    @caso
    def espaco_restaurar_pelo_botao():
        e = tm.Espaco(str(ORIGEM / 'Documentos'), tela_cheia=False)
        e.resize(1280, 800)
        e.mostrar()
        e.ir(0)
        a = e.frente.arvore
        it = [a.topLevelItem(i) for i in range(a.topLevelItemCount()) if a.topLevelItem(i).text(0) == 'carta.txt'][0]
        it.setSelected(True)
        app.processEvents()
        assert e.b_restaurar.isEnabled()
        clicar(e.b_restaurar)
        assert esperar(lambda: not e.isVisible(), 3), 'não fechou depois de restaurar'
        assert (ORIGEM / 'Documentos' / 'carta.txt').read_text() == 'versão 1'
        assert (ORIGEM / 'Documentos' / 'carta (original).txt').read_text() == 'versão nova'

    @caso
    def espaco_sem_disco_mostra_indisponivel():
        cfg = tm.ler_config()
        cfg['destino'] = str(BASE / 'sumiu')
        tm.gravar_config(cfg)
        e = tm.Espaco(None, tela_cheia=False)
        e.resize(1000, 700)
        e.mostrar()
        assert e.entradas == [None] and 'Disco de backup indisponível' in e.frente.vazio.text()
        assert e.frente.vazio.isVisible()
        e.close()
        cfg['destino'] = str(DESTINO)
        tm.gravar_config(cfg)

    # ------------------------------------------------------------ janela de ajustes
    @caso
    def ajustes_mostram_datas_e_espaco():
        if not (ORIGEM / 'Documentos').exists():
            nova_origem()
        novo_destino()
        for d in ('2026-12-20-090000', '2026-12-22-090000'):
            (pasta_maquina() / d).mkdir()
        j = tm.Preferencias()
        j.show()
        app.processEvents()
        assert j.r_disco.text() == 'disco', j.r_disco.text()
        assert 'disponíveis de' in j.r_espaco.text(), j.r_espaco.text()
        assert j.valores['antigo'].text() == '20 de dezembro de 2026, 09:00', j.valores['antigo'].text()
        esperado = tm.data_legivel(datetime(2026, 12, 22, 9, 0))
        assert j.valores['ultimo'].text() == esperado, j.valores['ultimo'].text()
        assert j.valores['proximo'].text().startswith(('Hoje, ', 'Amanhã, ')), j.valores['proximo'].text()
        assert j.chave.ligado and j.c_auto.isChecked() and j.c_auto.isEnabled(), 'chave/caixa'
        assert not j.caixa_prog.isVisible(), tm.ler_estado()
        cfg = tm.ler_config()
        cfg['destino'] = str(BASE / 'sumiu')
        tm.gravar_config(cfg)
        j.atualizar(forcar=True)
        assert j.r_espaco.text() == 'Disco de backup indisponível'
        assert not j.r_aviso.isHidden() and not j.b_agora.isEnabled() and not j.b_entrar.isEnabled(), 'aviso/botões'
        cfg['destino'] = str(DESTINO)
        tm.gravar_config(cfg)
        j.close()

    @caso
    def timer_liga_e_desliga_pelo_systemctl_falso():
        LOG_SYSTEMCTL.unlink(missing_ok=True)
        novo_destino()
        j = tm.Preferencias()
        j.show()
        app.processEvents()
        j.c_auto.setChecked(False)
        assert tm.ler_config()['automatico'] is False
        assert j.valores['proximo'].text() == 'Backup automático desativado'
        j.c_auto.setChecked(True)
        clicar(j.chave)                                                   # desliga o Time Machine
        assert tm.ler_config()['ativo'] is False and not j.c_auto.isEnabled()
        clicar(j.chave)
        linhas = LOG_SYSTEMCTL.read_text().split('\n')[:-1]
        u = 'macbook-timemachine-backup.timer'
        assert linhas == [f'--user disable --now {u}', f'--user enable --now {u}', f'--user disable --now {u}',
                          f'--user enable --now {u}'], linhas
        # sem disco: ligar abre a seleção; cancelada, nada é ligado
        cfg = tm.ler_config()
        cfg.update(destino='', ativo=False)
        tm.gravar_config(cfg)
        j.atualizar(forcar=True)
        assert not j.c_auto.isEnabled()

        class Cancela:
            def __init__(self, *a, **k):
                self.escolhido, self.remover = None, False

            def exec_(self):
                return 0
        j._abrir_dialogo = Cancela
        n = len(LOG_SYSTEMCTL.read_text())
        clicar(j.chave)
        assert not j.chave.ligado and len(LOG_SYSTEMCTL.read_text()) == n, 'ligou sem disco'
        j.close()

    @caso
    def selecionar_disco_prepara_destino():
        LOG_SYSTEMCTL.unlink(missing_ok=True)
        novo = BASE / 'disco2'
        novo.mkdir()

        class Escolhe:
            def __init__(self, *a, **k):
                self.escolhido, self.remover = str(novo), False

            def exec_(self):
                return 1
        j = tm.Preferencias()
        j._abrir_dialogo = Escolhe
        j.selecionar_disco()
        cfg = tm.ler_config()
        assert cfg['destino'] == str(novo.resolve()) and cfg['ativo'], cfg
        assert (novo / 'Backups.backupdb' / 'macteste').is_dir()
        assert 'enable --now' in LOG_SYSTEMCTL.read_text()
        assert j.r_disco.text() == 'disco2'

        class Remove(Escolhe):
            def __init__(self, *a, **k):
                self.escolhido, self.remover = None, True
        j._abrir_dialogo = Remove
        j.selecionar_disco()
        assert tm.ler_config()['destino'] == '' and LOG_SYSTEMCTL.read_text().endswith('disable --now '
                                                                                       'macbook-timemachine-backup.timer\n')
        assert j.r_disco.text() == 'Nenhum disco de backup'
        d = tm.DialogoDisco(None, volumes=[{'ponto': str(novo), 'nome': 'disco2', 'fs': 'ext4', 'rede': False}])
        assert d.lista.count() == 1 and not d.vazio.isVisible()
        cfg['destino'] = str(DESTINO)
        tm.gravar_config(cfg)
        j.close()

    @caso
    def opcoes_adicionam_e_removem_exclusoes():
        d = tm.DialogoOpcoes()
        d.adicionar(str(ORIGEM / 'Documentos' / 'Projetos'))
        assert d.lista.count() == 1 and d.lista.item(0).text() == '~/Documentos/Projetos', d.lista.item(0).text()
        d.salvar()
        assert tm.ler_config()['exclusoes'] == [str((ORIGEM / 'Documentos' / 'Projetos').resolve())]
        d = tm.DialogoOpcoes()
        d.lista.item(0).setSelected(True)
        d.remover()
        d.salvar()
        assert tm.ler_config()['exclusoes'] == []

    @caso
    def progresso_na_janela():
        tm.gravar_estado(fase='copiando', pid=os.getpid(), pct=45, bytes=1_234_000_000, restante='0:02:10')
        j = tm.Preferencias()
        j.show()
        j.atualizar()
        assert j.caixa_prog.isVisible() and j.barra.valor == 45, j.barra.valor
        assert '45%' in j.r_prog.text() and '1,2 GB' in j.r_prog.text(), j.r_prog.text()
        assert j.b_agora.text() == 'Parar Backup'
        tm.gravar_estado(fase='copiando', pid=999999999)                 # processo morto: estado velho
        j.atualizar()
        assert not j.caixa_prog.isVisible() and j.b_agora.text() == 'Fazer Backup Agora'
        tm.gravar_estado(fase=None)
        j.close()

    # ------------------------------------------------------------ linha de comando
    @caso
    def linha_de_comando_backup_agora():
        env = dict(os.environ)
        r = subprocess.run([sys.executable, str(TM), '--version'], capture_output=True, text=True, env=env)
        assert r.stdout.startswith('macbook-timemachine '), r.stdout
        cfg = tm.ler_config()
        cfg['automatico'] = False
        tm.gravar_config(cfg)
        antes = nomes_backups()
        r = subprocess.run([sys.executable, str(TM), '--backup-agora'], capture_output=True, text=True, env=env,
                           timeout=120)
        assert r.returncode == 0 and 'nada a fazer' in r.stdout and nomes_backups() == antes, r.stdout
        cfg['automatico'] = True
        tm.gravar_config(cfg)
        r = subprocess.run([sys.executable, str(TM), '--backup-agora'], capture_output=True, text=True, env=env,
                           timeout=120)
        assert r.returncode == 0 and 'Backup concluído' in r.stdout, r.stdout + r.stderr
        assert len(nomes_backups()) == len(antes) + 1
        cfg['destino'] = str(BASE / 'sumiu')
        tm.gravar_config(cfg)
        r = subprocess.run([sys.executable, str(TM), '--backup-agora'], capture_output=True, text=True, env=env,
                           timeout=60)
        assert r.returncode == 0 and 'Disco de backup indisponível' in r.stdout, r.stdout
        cfg['destino'] = str(DESTINO)
        tm.gravar_config(cfg)

    so = os.environ.get('SO', '')
    sel = [c for c in casos if so in c.__name__]
    ok = 0
    for c in sel:
        try:
            c()
            ok += 1
            print(f'OK    timemachine: {c.__name__.replace("_", " ")}')
        except Exception as e:
            print(f'FALHA timemachine: {c.__name__.replace("_", " ")}\n        → {e}')
            if os.environ.get('DEPURAR'):
                traceback.print_exc()
    print(f'== Time Machine: {ok}/{len(sel)} OK')
    for raiz, dirs, _f in os.walk(BASE):
        for d in dirs:
            try:
                os.chmod(os.path.join(raiz, d), 0o755)
            except OSError:
                pass
    shutil.rmtree(BASE, ignore_errors=True)
    return 0 if ok == len(sel) else 1


if __name__ == '__main__':
    sys.exit(main())
