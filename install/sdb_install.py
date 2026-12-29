#!/usr/bin/env python3
"""Установка, запуск и отладка пакета на телевизоре Samsung в режиме разработчика без Tizen Studio.
Реализация протокола SDB (порт 26101) на чистом Python; идея и команды взяты из установщика Free My TV (MIT).

    python3 tools/sdb_install.py install TV_IP dist/tv-cinema-0.1.0.wgt   # установить/обновить и запустить
    python3 tools/sdb_install.py launch TV_IP                              # запустить
    python3 tools/sdb_install.py debug TV_IP                               # запустить с Web Inspector, печатает порт
    python3 tools/sdb_install.py uninstall TV_IP                           # удалить

Перед первой установкой на телевизоре: Apps → 1 2 3 4 5 → Developer mode On, Host PC IP = адрес этого компьютера → перезагрузка.
"""
import os
import re
import socket
import struct
import sys
import time
import zipfile

PORT = 26101
MAX_DATA = 4096
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def manifest_text():
    """config.xml проекта: из корня репозитория или рядом со скриптом (зеркало инструментов на переходе)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(ROOT, 'config.xml'), os.path.join(here, 'config.xml')):
        if os.path.exists(candidate):
            return open(candidate, encoding='utf-8').read()
    sys.exit('Нет config.xml (искали в %s и %s)' % (ROOT, here))


def app_ids(wgt=None):
    if wgt:
        with zipfile.ZipFile(wgt) as z:
            manifest = z.read('config.xml').decode('utf-8')
    else:
        manifest = manifest_text()
    tag = re.search(r'<tizen:application[^>]*>', manifest).group(0)
    return re.search(r'\bid="([^"]+)"', tag).group(1), re.search(r'\bpackage="([^"]+)"', tag).group(1)


class Sdb:
    def __init__(self, ip, sock=None):
        self.sock = sock or socket.create_connection((ip, PORT), timeout=15)
        self.buf = b''
        self.next_id = 1
        self.okay, self.inbox, self.closed = {}, {}, set()
        self.send(b'CNXN', 0x01000000, MAX_DATA, b'host::\0')
        cmd, _, max_data, data = self.read()
        if cmd != b'CNXN':
            raise ConnectionError('телевизор ответил %r вместо CNXN' % cmd)
        self.max = min(max_data, MAX_DATA)
        self.banner = data.rstrip(b'\0').decode('utf-8', 'replace')

    def send(self, cmd, arg0, arg1, data=b''):
        c = struct.unpack('<I', cmd)[0]
        self.sock.sendall(struct.pack('<6I', c, arg0, arg1, len(data), sum(data) & 0xFFFFFFFF, c ^ 0xFFFFFFFF) + data)

    def _recv(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError('соединение закрыто')
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def read(self):
        cmd, arg0, arg1, n, _, _ = struct.unpack('<6I', self._recv(24))
        return struct.pack('<I', cmd), arg0, arg1, self._recv(n) if n else b''

    def pump(self):
        cmd, remote, local, data = self.read()
        if cmd == b'OKAY':
            self.okay[local] = remote
        elif cmd == b'WRTE':
            self.inbox[local] = self.inbox.get(local, b'') + data
            self.send(b'OKAY', local, remote)
        elif cmd == b'CLSE':
            self.closed.add(local)

    def open(self, service):
        local, self.next_id = self.next_id, self.next_id + 1
        self.send(b'OPEN', local, 0, service.encode() + b'\0')
        while local not in self.okay:
            if local in self.closed:
                raise ConnectionError('телевизор отказал: ' + service)
            self.pump()
        return local, self.okay.pop(local)

    def write(self, stream, data):
        local, remote = stream
        self.send(b'WRTE', local, remote, data)
        while local not in self.okay:
            if local in self.closed:
                raise ConnectionError('поток закрыт')
            self.pump()
        del self.okay[local]

    def read_until(self, stream, done, seconds):
        local = stream[0]
        end = time.time() + seconds
        while time.time() < end and local not in self.closed and not done(self.inbox.get(local, b'')):
            self.sock.settimeout(max(0.1, end - time.time()))
            try:
                self.pump()
            except socket.timeout:
                break
        self.sock.settimeout(15)
        return self.inbox.pop(local, b'')

    def shell(self, command, until=None, seconds=20):
        stream = self.open('shell:' + command)
        out = self.read_until(stream, lambda t: bool(until and re.search(until, t.decode('utf-8', 'replace'))), seconds)
        return out.decode('utf-8', 'replace')

    def capabilities(self):
        text = self.read_until(self.open('capability:'), lambda t: False, 5).decode('utf-8', 'replace')
        return dict(line.split(':', 1) for line in text.splitlines() if ':' in line)

    def push(self, path, data):
        stream = self.open('sync:')
        spec = ('%s,%d' % (path, 0o100644)).encode()
        self.write(stream, b'SEND' + struct.pack('<I', len(spec)) + spec)
        step = self.max - 8
        for i in range(0, len(data), step):
            part = data[i:i + step]
            self.write(stream, b'DATA' + struct.pack('<I', len(part)) + part)
        self.write(stream, b'DONE' + struct.pack('<I', int(time.time())))
        answer = self.read_until(stream, lambda t: len(t) >= 8, 60)
        if answer[:4] != b'OKAY':
            raise ConnectionError('файл не принят: ' + answer[8:].decode('utf-8', 'replace'))
        self.send(b'WRTE', stream[0], stream[1], b'QUIT' + struct.pack('<I', 0))


def connect(ip, sock=None):
    try:
        sdb = Sdb(ip, sock)
    except (OSError, ConnectionError) as e:
        sys.exit('Нет связи с телевизором по порту %d (%s). Проверьте Developer mode и Host PC IP, перезагрузите телевизор.' % (PORT, e))
    caps = sdb.capabilities()
    print('Телевизор: %s, Tizen %s' % (sdb.banner, caps.get('platform_version', '?')))
    return sdb, caps


def install(ip, wgt, sock=None, launch=True):
    app_id, package = app_ids(wgt)
    with zipfile.ZipFile(wgt) as z:
        if 'author-signature.xml' not in z.namelist():
            sys.exit('пакет не подписан')
    sdb, caps = connect(ip, sock)
    remote = caps.get('sdk_toolpath', '/home/owner/share/tmp/sdk_tools').rstrip('/') + '/' + os.path.basename(wgt)
    print('Копирую пакет…')
    sdb.push(remote, open(wgt, 'rb').read())
    print('Устанавливаю…')
    out = sdb.shell('0 vd_appinstall %s %s' % (package, remote), r'spend time', 180)
    if not re.search(r'install completed', out):
        sys.exit('Установка не завершена. Ответ телевизора:\n' + out.strip())
    if launch:
        sdb.shell('0 was_execute ' + app_id, r'launched|spend time', 20)
    print('Установлено и запущено.' if launch else 'Установлено.')


def launch(ip, sock=None, app_id=None):
    app_id = app_id or app_ids()[0]
    sdb, _ = connect(ip, sock)
    print(sdb.shell('0 was_execute ' + app_id, r'launched|spend time', 20).strip())


def debug(ip, sock=None):
    app_id, _ = app_ids()
    sdb, _ = connect(ip, sock)
    out = sdb.shell('0 debug %s 300' % app_id, r'port:\s*\d+|failed|spend time', 30)
    print(out.strip())
    m = re.search(r'port:\s*(\d+)', out)
    return int(m.group(1)) if m else None


def uninstall(ip, sock=None):
    _, package = app_ids()
    sdb, _ = connect(ip, sock)
    out = sdb.shell('0 vd_appuninstall ' + package, r'spend time', 120)
    print(out.strip() or 'Телевизор не ответил; удалите через Apps → приложение → Удалить.')


if __name__ == '__main__':
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd, ip = sys.argv[1], sys.argv[2]
    if cmd == 'install':
        install(ip, sys.argv[3])
    elif cmd == 'launch':
        launch(ip, None, sys.argv[3] if len(sys.argv) > 3 else None)
    elif cmd == 'debug':
        debug(ip)
    elif cmd == 'uninstall':
        uninstall(ip)
    else:
        sys.exit(__doc__)
