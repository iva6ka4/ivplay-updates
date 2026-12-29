#!/usr/bin/env python3
"""Установка Ivashka Play: находит телевизор или приставку в домашней сети и ставит подходящий файл.

    python3 install.py                найти устройства и установить
    python3 install.py 192.168.1.20   сразу по адресу устройства
    python3 install.py --check        только показать, что найдено
    python3 install.py --yandex       Яндекс ТВ: открыть страницу загрузки и показать файл

Компьютер и телевизор должны быть в одной сети. Нужен Python 3.8 или новее;
в Windows его скачает install-windows.bat.
"""
import glob
import io
import json
import os
import platform
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sdb_install  # noqa: E402

APP = 'ru.tvcinema78.app'
CLOUD = 'https://dialogs.yandex.ru/developer/quick-apps/start'
ADB_URL = 'https://dl.google.com/android/repository/platform-tools-latest-%s.zip'
CNXN = struct.unpack('<I', b'CNXN')[0]


def package(kind):
    found = sorted(glob.glob(os.path.join(HERE, '*-' + kind)))
    if not found:
        sys.exit('Рядом со скриптом нет файла для этого устройства (*-%s). Скачайте папку install целиком.' % kind)
    return found[-1]


def my_address(ip='192.168.1.1'):
    """Адрес этого компьютера в той же сети, что и телевизор (пакеты при этом не отправляются)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 9))
        return s.getsockname()[0]
    except OSError:
        return ''
    finally:
        s.close()


def my_networks():
    """Свои адреса домашней сети: при включённом VPN главный маршрут ведёт не туда."""
    try:
        cmd = ['ipconfig'] if os.name == 'nt' else ['ifconfig'] if sys.platform == 'darwin' else ['ip', '-4', 'addr']
        text = subprocess.run(cmd, stdout=subprocess.PIPE).stdout.decode('utf-8', 'replace')
    except OSError:
        text = ''
    found = re.findall(r'(?:inet |IPv4[^\r\n]*: )(\d+\.\d+\.\d+\.\d+)', text) + [my_address()]
    home = [a for a in found if re.match(r'192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.', a)]
    return sorted(set(home), key=lambda a: (not a.startswith('192.168.'), a))[:4]


# ---------- поиск ----------
def samsung(ip):
    """Телевизор Samsung отвечает на 8001 описанием. Одного открытого порта мало: VPN отвечает за любой адрес."""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://%s:8001/api/v2/' % ip, timeout=1.5) as r:
            d = json.loads(r.read().decode('utf-8', 'replace')).get('device', {})
    except (OSError, ValueError):
        return None
    if 'modelName' not in d:
        return None
    title = 'Samsung %s («%s»)' % (d['modelName'], d.get('name', '').strip()) if d.get('name') else 'Samsung ' + d['modelName']
    return {'ip': ip, 'kind': 'samsung', 'name': title, 'dev': str(d.get('developerMode', '')) == '1', 'host': d.get('developerIP', '')}


def android(ip):
    """Включённая отладка по сети: устройство отвечает на приветствие ADB. До разрешения на экране модель неизвестна,
    а если устройство пускает сразу, но не называет модель Android, это не телевизор (например, умная колонка)."""
    try:
        with socket.create_connection((ip, 5555), timeout=1) as s:
            s.settimeout(2)
            hello = b'host::\0'
            s.sendall(struct.pack('<6I', CNXN, 0x01000000, 4096, len(hello), sum(hello), CNXN ^ 0xFFFFFFFF) + hello)
            answer = s.recv(4)
            if answer in (b'AUTH', b'STLS'):
                return {'ip': ip, 'kind': 'android', 'name': 'Android TV с включённой отладкой'}
            if answer == b'CNXN':
                time.sleep(0.3)
                model = re.search(rb'ro\.product\.model=([^;\0]+)', s.recv(4096))
                if model:
                    return {'ip': ip, 'kind': 'android', 'name': 'Android, ' + model.group(1).decode('utf-8', 'replace')}
    except OSError:
        pass
    return None


def yandex(address, seconds=3):
    """Устройства Яндекса сами сообщают о себе в сети (mDNS, _yandexio._tcp): адрес и модель."""
    query = struct.pack('>6H', 0, 0, 1, 0, 0, 0) + b'\x09_yandexio\x04_tcp\x05local\x00' + struct.pack('>2H', 12, 0x8001)
    found = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((address, 0))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        s.settimeout(0.5)
        end = time.time() + seconds
        for _ in range(2):
            s.sendto(query, ('224.0.0.251', 5353))
        while time.time() < end:
            try:
                data, (ip, _) = s.recvfrom(9000)
            except socket.timeout:
                continue
            m = re.search(rb'platform=([\w-]+)', data)
            if m:
                found[ip] = m.group(1).decode()
    except OSError:
        pass
    finally:
        s.close()
    return found


def look(ip):
    return samsung(ip) or android(ip)


def search():
    devices, speakers = {}, set()
    for mine in my_networks():
        net = mine.rsplit('.', 1)[0]
        print('Ищу в сети %s.x…' % net, flush=True)
        for ip, model in yandex(mine).items():
            if re.search(r'module|tv', model):
                devices[ip] = {'ip': ip, 'kind': 'yandex', 'name': 'Яндекс, ' + model}
            else:
                speakers.add(ip)               # колонка: с открытой отладкой она выдаёт себя за телефон на Android
        with ThreadPoolExecutor(128) as pool:
            for d in pool.map(look, ['%s.%d' % (net, i) for i in range(1, 255) if '%s.%d' % (net, i) != mine]):
                if d and d['ip'] not in speakers:
                    devices[d['ip']] = d      # с включённой отладкой Яндекс ставится как Android
    return sorted(devices.values(), key=lambda d: d['ip'])


# ---------- установка ----------
def developer_mode(d, mine):
    print('\nТелевизор пока не пускает этот компьютер. Один раз сделайте на нём:')
    print('  1. Откройте Apps и наберите на пульте 1 2 3 4 5.')
    print('  2. Developer mode: On. Host PC IP: %s' % mine)
    print('  3. Нажмите OK, выключите телевизор, подержав кнопку питания, и включите снова.')
    print('Затем запустите установку ещё раз.')
    if d.get('dev') and d.get('host'):
        print('(Режим уже включён, но для другого компьютера: %s.)' % d['host'])


def install_samsung(d, launch=True):
    ip, mine = d['ip'], my_address(d['ip'])
    if not d['dev'] or (d['host'] and d['host'] != mine):
        developer_mode(d, mine)
        return False
    sdb, caps = sdb_install.connect(ip)
    sdb.sock.close()
    ver = caps.get('platform_version', '0')
    major = int(re.match(r'\d+', ver).group(0)) if re.match(r'\d+', ver) else 0
    if major >= 7:
        print('Это телевизор 2023 года или новее (Tizen %s): он принимает только пакеты с сертификатом Samsung. Эта сборка не встанет.' % ver)
        return False
    time.sleep(1)                              # телевизор держит одно соединение за раз
    sdb_install.install(ip, package('tizen6.wgt' if major == 6 else 'tizen4.wgt'), launch=launch)
    return True


def adb_path():
    ready = shutil.which('adb')
    if ready:
        return ready
    system = {'Darwin': 'darwin', 'Windows': 'windows', 'Linux': 'linux'}.get(platform.system())
    if not system:
        sys.exit('Нет программы adb для этой системы.')
    folder = os.path.join(tempfile.gettempdir(), 'ivplay-adb')
    exe = os.path.join(folder, 'platform-tools', 'adb.exe' if system == 'windows' else 'adb')
    if not os.path.exists(exe):
        print('Скачиваю adb с сайта Google…')
        with urllib.request.urlopen(ADB_URL % system, timeout=120) as r:
            zipfile.ZipFile(io.BytesIO(r.read())).extractall(folder)
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IXUSR)
    return exe


def install_android(d, launch=True):
    adb, target = adb_path(), d['ip'] + ':5555'

    def run(*a):
        r = subprocess.run([adb, *a], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=240)
        return r.stdout.decode('utf-8', 'replace').strip()
    run('connect', target)
    print('Если на телевизоре появился вопрос об отладке, выберите «Разрешить».')
    for _ in range(30):
        if run('-s', target, 'get-state') == 'device':
            break
        time.sleep(2)
        run('connect', target)
    else:
        print('Телевизор не разрешил подключение.')
        return False
    if not run('-s', target, 'shell', 'getprop', 'ro.build.version.sdk').isdigit():
        print('Это не Android TV, приложение сюда не поставить.')
        return False
    print('Устанавливаю…')
    out = run('-s', target, 'install', '-r', package('android.apk'))
    if 'Success' not in out:
        print('Не установилось. Ответ устройства:\n' + out[-600:])
        return False
    if launch:
        run('-s', target, 'shell', 'am', 'start', '-n', APP + '/.MainActivity')
    print('Установлено.')
    return True


def install_yandex(d=None, launch=True):
    apk = package('android.apk')
    print('\nЯндекс не даёт ставить приложения с компьютера напрямую. Быстрее всего через ваш аккаунт Яндекса:')
    print('  1. В открывшемся браузере войдите в тот же аккаунт, что и на приставке.')
    print('  2. Нажмите «Загрузить приложение» и выберите файл %s' % os.path.basename(apk))
    print('  3. На приставке: Приложения → YaOS Store → значок загрузки вверху → установите Ivashka Play.')
    print('Файл: ' + apk)
    if launch:
        webbrowser.open(CLOUD)
        if sys.platform == 'darwin':
            subprocess.run(['open', '-R', apk])
        elif os.name == 'nt':
            subprocess.run(['explorer', '/select,', apk])
    return True


INSTALL = {'samsung': install_samsung, 'android': install_android, 'yandex': install_yandex}


def main():
    flags = [a for a in sys.argv[1:] if a.startswith('-')]
    where = [a for a in sys.argv[1:] if not a.startswith('-')]
    if set(flags) - {'--check', '--yandex', '--no-launch'} or len(where) > 1:
        sys.exit(__doc__)
    if '--yandex' in flags:
        install_yandex()
        return
    if where:
        d = look(where[0])
        if not d:
            sys.exit('%s не отвечает как Samsung или Android TV с отладкой. Для Яндекс ТВ запустите с --yandex.' % where[0])
        devices = [d]
    else:
        devices = search()
    if not devices:
        sys.exit('Ничего не нашлось. Проверьте, что телевизор включён и находится в той же сети, а VPN на компьютере выключен.\n'
                 'Для Яндекс ТВ запустите с --yandex.')
    print()
    for i, d in enumerate(devices, 1):
        print('  %d. %s — %s' % (i, d['name'], d['ip']))
    if '--check' in flags:
        return
    pick = 1
    if not where:                              # адрес не назван: без подтверждения ничего не ставим, даже если устройство одно
        answer = input('\nНа какое устройство ставить? Введите номер, Enter — выйти: ').strip()
        if not answer:
            return
        if not answer.isdigit() or not 1 <= int(answer) <= len(devices):
            sys.exit('Нет такого номера.')
        pick = int(answer)
    d = devices[pick - 1]
    if not INSTALL[d['kind']](d, launch='--no-launch' not in flags):
        sys.exit(1)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit('\nОстановлено.')
