import os
import sys
import logging
import shutil
import subprocess

logger = logging.getLogger(__name__)

IS_WINDOWS = (sys.platform == 'win32')

DISTRO_FAMILY = None
PKG_MANAGER = None
PKG_INSTALL_CMD = None
PRIVILEGE_ELEVATOR = None

def _detect_distro():
    global DISTRO_FAMILY
    if IS_WINDOWS:
        DISTRO_FAMILY = 'win'
        logger.info("Windows detected; no system package manager available")
        return
    try:
        info = {}
        for p in ['/etc/os-release', '/usr/lib/os-release']:
            if os.path.exists(p):
                with open(p) as f:
                    for line in f:
                        line = line.strip()
                        if '=' in line:
                            k, v = line.split('=', 1)
                            info[k] = v.strip('"\'')
                break
        distro_id = info.get('ID', '').lower()
        distro_like = info.get('ID_LIKE', '').lower()
        if distro_id in ('ubuntu', 'debian', 'linuxmint', 'pop', 'kali', 'elementary') or \
           'debian' in distro_like:
            DISTRO_FAMILY = 'deb'
        elif distro_id in ('fedora', 'rhel', 'centos', 'rocky', 'almalinux') or \
             'fedora' in distro_like or 'rhel' in distro_like:
            DISTRO_FAMILY = 'rpm'
        elif distro_id in ('arch', 'manjaro', 'endeavouros', 'garuda') or \
             'arch' in distro_like:
            DISTRO_FAMILY = 'arch'
        elif distro_id in ('opensuse', 'suse') or 'suse' in distro_like:
            DISTRO_FAMILY = 'suse'
        elif distro_id == 'alpine':
            DISTRO_FAMILY = 'alpine'
        elif distro_id == 'void':
            DISTRO_FAMILY = 'void'
        else:
            DISTRO_FAMILY = 'deb'
        logger.info(f"Detected distro family: {DISTRO_FAMILY} (id={distro_id})")
    except Exception as e:
        DISTRO_FAMILY = 'deb'
        logger.warning(f"Distro detection failed, defaulting to deb: {e}")


def _detect_pkg_manager():
    global PKG_MANAGER, PKG_INSTALL_CMD
    if IS_WINDOWS:
        PKG_MANAGER = None
        PKG_INSTALL_CMD = None
        logger.info("No package manager on Windows (use bundled or manual tools)")
        return
    mgrs = {
        'deb':   ('apt-get', ['apt-get', 'install', '-y']),
        'rpm':   ('dnf',     ['dnf', 'install', '-y']),
        'arch':  ('pacman',  ['pacman', '-S', '--noconfirm']),
        'suse':  ('zypper',  ['zypper', 'install', '-y']),
        'alpine':('apk',     ['apk', 'add']),
        'void':  ('xbps-install', ['xbps-install', '-y']),
    }
    family_pkg = mgrs.get(DISTRO_FAMILY, mgrs['deb'])
    preferred, cmd = family_pkg
    if shutil.which(preferred):
        PKG_MANAGER = preferred
        PKG_INSTALL_CMD = cmd
        logger.info(f"Package manager: {PKG_MANAGER}")
        return
    for name, (_, cmd_tpl) in mgrs.items():
        if shutil.which(name):
            PKG_MANAGER = name
            PKG_INSTALL_CMD = cmd_tpl
            logger.info(f"Package manager (fallback): {PKG_MANAGER}")
            return
    PKG_MANAGER = None
    PKG_INSTALL_CMD = None
    logger.error("No supported package manager found")


def _test_elevator(cmd, timeout=5):
    try:
        test_args = [cmd, 'true']
        if cmd in ('sudo', 'doas'):
            test_args = [cmd, '-n', 'true']
        r = subprocess.run(test_args, capture_output=True, timeout=timeout)
        return r.returncode == 0
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return False


def _detect_privilege_elevator():
    global PRIVILEGE_ELEVATOR
    if IS_WINDOWS:
        PRIVILEGE_ELEVATOR = None
        return
    if PRIVILEGE_ELEVATOR is not None:
        return
    candidates = ['pkexec', 'sudo', 'doas']
    for c in candidates:
        if c == 'pkexec':
            if shutil.which('pkexec'):
                PRIVILEGE_ELEVATOR = 'pkexec'
                logger.info("Privilege elevator: pkexec (assumed)")
                return
        elif shutil.which(c) and _test_elevator(c):
            PRIVILEGE_ELEVATOR = c
            logger.info(f"Privilege elevator: {PRIVILEGE_ELEVATOR} (verified)")
            return
    PRIVILEGE_ELEVATOR = None
    logger.info("No working privilege elevator found")


_detect_distro()
_detect_pkg_manager()


def _build_zoo():
    """Build the ZOO archiver from source (no distro package exists)."""
    install_dir = '/usr/lib/stuffedbeaver/bin'
    if not os.access(os.path.dirname(install_dir), os.W_OK):
        install_dir = os.path.expanduser('~/.local/share/stuffedbeaver/bin')
    os.makedirs(install_dir, exist_ok=True)
    if shutil.which('zoo', path=install_dir):
        os.environ['PATH'] = install_dir + os.pathsep + os.environ.get('PATH', '')
        return True
    if not shutil.which('gcc') or not shutil.which('make'):
        logger.error("Cannot build zoo: gcc/make not available")
        return False
    url = 'https://github.com/troglobit/zoo/releases/download/v2.10/zoo210.tar.gz'
    import tempfile
    tmp = tempfile.mkdtemp()
    tarpath = os.path.join(tmp, 'zoo210.tar.gz')
    try:
        if shutil.which('wget'):
            subprocess.run(['wget', '-q', url, '-O', tarpath],
                           capture_output=True, timeout=120)
        elif shutil.which('curl'):
            subprocess.run(['curl', '-sL', url, '-o', tarpath],
                           capture_output=True, timeout=120)
        else:
            logger.error("Cannot download zoo: no wget/curl")
            return False
        if not os.path.exists(tarpath) or os.path.getsize(tarpath) == 0:
            logger.error("zoo download failed")
            return False
        src = os.path.join(tmp, 'zoo-src')
        os.makedirs(src, exist_ok=True)
        subprocess.run(['tar', '-xzf', tarpath, '-C', src],
                       capture_output=True, timeout=60)
        makefile = os.path.join(src, 'makefile')
        if not os.path.exists(makefile):
            logger.error("zoo source makefile missing")
            return False
        cflags = "-c -O2 -DGENERIC -DANSI_HDRS -DNO_STDIO_FN -DSTDARG -DANSI_PROTO"
        subprocess.run(['sed', '-i', r'/^[a-z]*\.o: \/usr\/include\//d', makefile],
                       check=False)
        br = subprocess.run(
            ['make', '-f', makefile, 'CFLAGS=' + cflags,
             'EXTRA=-DBIG_MEM -DNDEBUG', 'zoo', 'fiz'],
            cwd=src, capture_output=True, text=True, timeout=300,
        )
        if br.returncode != 0:
            logger.error("zoo build failed")
            return False
        for b in ('zoo', 'fiz'):
            srcbin = os.path.join(src, b)
            if os.path.exists(srcbin):
                shutil.copy(srcbin, os.path.join(install_dir, b))
                os.chmod(os.path.join(install_dir, b), 0o755)
        os.environ['PATH'] = install_dir + os.pathsep + os.environ.get('PATH', '')
        logger.info(f"zoo built and installed to {install_dir}")
        return os.path.exists(os.path.join(install_dir, 'zoo'))
    except Exception as e:
        logger.error(f"zoo build error: {e}")
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


TOOL_MAP = {
    '7z': {
        'packages': {'deb': ['p7zip-full'], 'rpm': ['p7zip', 'p7zip-plugins'],
                     'arch': ['p7zip'], 'alpine': ['p7zip']},
        'pip': [],
        'desc': '7-Zip archiver',
    },
    'rar': {
        'packages': {'deb': ['rar', 'unrar'], 'rpm': ['rar', 'unrar'],
                     'arch': ['rar'], 'alpine': ['rar']},
        'pip': [],
        'desc': 'RAR archiver CLI',
    },
    'arj': {
        'packages': {'deb': ['arj'], 'rpm': ['arj'],
                     'arch': ['arj'], 'alpine': ['arj']},
        'pip': [],
        'desc': 'ARJ archiver',
    },
    'cpio': {
        'packages': {'deb': ['cpio'], 'rpm': ['cpio'],
                     'arch': ['cpio'], 'alpine': ['cpio']},
        'pip': [],
        'desc': 'GNU cpio',
    },
    'lzip': {
        'packages': {'deb': ['lzip'], 'rpm': ['lzip'],
                     'arch': ['lzip'], 'alpine': ['lzip']},
        'pip': [],
        'desc': 'LZip compressor',
    },
    'mksquashfs': {
        'packages': {'deb': ['squashfs-tools'], 'rpm': ['squashfs-tools'],
                     'arch': ['squashfs-tools'], 'alpine': ['squashfs-tools']},
        'pip': [],
        'desc': 'SquashFS tools',
    },
    'compress': {
        'packages': {'deb': ['ncompress'], 'rpm': ['ncompress'],
                     'arch': ['ncompress'], 'alpine': ['ncompress']},
        'pip': [],
        'desc': 'Unix Compress (.Z)',
    },
    'dpkg-deb': {
        'packages': {'deb': ['dpkg'], 'rpm': ['dpkg'],
                     'arch': ['dpkg'], 'alpine': ['dpkg']},
        'pip': [],
        'desc': 'Debian package tools',
    },
    'genisoimage': {
        'packages': {'deb': ['genisoimage'], 'rpm': ['genisoimage', 'xorriso'],
                     'arch': ['cdrtools'], 'alpine': ['cdrkit']},
        'pip': [],
        'desc': 'ISO creation tool (genisoimage)',
    },
    'mkisofs': {
        'packages': {'deb': ['genisoimage'], 'rpm': ['mkisofs'],
                     'arch': ['cdrtools'], 'alpine': ['cdrkit']},
        'pip': [],
        'desc': 'ISO creation tool (mkisofs)',
    },
    'xorriso': {
        'packages': {'deb': ['xorriso'], 'rpm': ['xorriso'],
                     'arch': ['libisoburn'], 'alpine': ['libisoburn']},
        'pip': [],
        'desc': 'ISO creation tool (xorriso)',
    },
    'fusepy': {
        'packages': {'deb': ['python3-fusepy'], 'rpm': ['python3-fusepy'],
                     'arch': ['python-fusepy'], 'alpine': ['py3-fusepy']},
        'pip': ['fusepy'],
        'desc': 'Python FUSE bindings',
    },
    'zoo': {
        'packages': {},
        'pip': [],
        'build': _build_zoo,
        'desc': 'ZOO archiver (built from source)',
    },
    'rarfile': {
        'packages': {},
        'pip': ['rarfile'],
        'desc': 'Python RAR module',
    },
    'patool': {
        'packages': {},
        'pip': ['patool'],
        'desc': 'Python archive tool wrapper',
    },
    'pycdlib': {
        'packages': {'deb': ['python3-pycdlib'], 'rpm': ['python3-pycdlib'],
                     'arch': ['python-pycdlib'], 'alpine': ['py3-pycdlib']},
        'pip': ['pycdlib'],
        'desc': 'Pure Python ISO9660 library',
    },
}

_INSTALL_CACHE = set()


def os_family():
    return DISTRO_FAMILY


def pkg_manager():
    return PKG_MANAGER


def tool_info(tool_name):
    entry = TOOL_MAP.get(tool_name)
    if entry:
        return entry
    fallback = {'packages': {DISTRO_FAMILY: [tool_name]}, 'pip': [], 'desc': tool_name}
    logger.debug(f"tool_info: {tool_name} not in TOOL_MAP, using fallback")
    return fallback


def check_tool(tool_name):
    return shutil.which(tool_name) is not None


def _check_package_installed_deb(pkg):
    try:
        r = subprocess.run(['dpkg', '-s', pkg], capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except Exception:
        return False


def _check_package_installed_rpm(pkg):
    try:
        r = subprocess.run(['rpm', '-q', pkg], capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except Exception:
        return False


def _check_package_installed(pkg):
    if DISTRO_FAMILY == 'deb':
        return _check_package_installed_deb(pkg)
    elif DISTRO_FAMILY == 'rpm':
        return _check_package_installed_rpm(pkg)
    return False


def install_system_packages(packages):
    if IS_WINDOWS:
        logger.info("System package install is not supported on Windows")
        return False
    if not packages or not PKG_INSTALL_CMD:
        if not packages:
            return True
        logger.error("No package manager available to install packages")
        return False

    pkgs_to_install = []
    for pkg in packages:
        if _check_package_installed(pkg):
            logger.debug(f"Package already installed: {pkg}")
            continue
        pkgs_to_install.append(pkg)

    if not pkgs_to_install:
        return True

    if PRIVILEGE_ELEVATOR is None:
        _detect_privilege_elevator()
    if not PRIVILEGE_ELEVATOR:
        logger.warning("No privilege elevator (pkexec/sudo/doas) found")
        return False

    try:
        if PKG_MANAGER == 'apt-get':
            r = subprocess.run(
                [PRIVILEGE_ELEVATOR, 'apt-get', 'update'],
                capture_output=True, text=True, timeout=120,
            )
            if r.returncode != 0:
                logger.warning(f"apt-get update failed (rc={r.returncode}), trying install anyway")

        cmd = [PRIVILEGE_ELEVATOR] + PKG_INSTALL_CMD + pkgs_to_install
        logger.info(f"Installing system packages: {' '.join(pkgs_to_install)} via {PKG_MANAGER}")
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if r.returncode == 0:
            logger.info(f"System packages installed: {pkgs_to_install}")
            return True
        else:
            logger.error(f"{PKG_MANAGER} install failed (rc={r.returncode}): {r.stderr.strip()}")
            return False
    except subprocess.TimeoutExpired:
        logger.error(f"{PKG_MANAGER} install timed out")
        return False
    except Exception as e:
        logger.error(f"{PKG_MANAGER} install error: {e}")
        return False


def install_pip_packages(packages):
    if not packages:
        return True
    pip = shutil.which('pip') or shutil.which('pip3')
    if not pip:
        logger.error("pip not found, cannot install Python packages")
        return False
    for pkg in packages:
        try:
            r = subprocess.run(
                [pip, 'show', pkg], capture_output=True, text=True, timeout=15,
            )
            if r.returncode == 0:
                logger.debug(f"pip package already installed: {pkg}")
                continue
        except Exception:
            pass
        logger.info(f"Installing pip package: {pkg}")
        try:
            r = subprocess.run(
                [pip, 'install', pkg], capture_output=True, text=True, timeout=300,
            )
            if r.returncode == 0:
                logger.info(f"Installed pip package: {pkg}")
            else:
                logger.error(f"pip install {pkg} failed (rc={r.returncode}): {r.stderr.strip()}")
                return False
        except subprocess.TimeoutExpired:
            logger.error(f"pip install {pkg} timed out")
            return False
        except Exception as e:
            logger.error(f"pip install {pkg} error: {e}")
            return False
    return True


def _try_import(tool_name):
    mod_name = tool_name.replace('-', '_').replace('.', '_')
    try:
        __import__(mod_name)
        return True
    except ImportError:
        return False


def ensure_tool(tool_name, force=False):
    if tool_name in _INSTALL_CACHE and not force:
        return True
    if check_tool(tool_name) or _try_import(tool_name):
        _INSTALL_CACHE.add(tool_name)
        return True
    info = tool_info(tool_name)
    logger.info(f"Tool '{tool_name}' ({info['desc']}) not found, attempting install")

    family_pkgs = info.get('packages', {})
    pkgs = family_pkgs.get(DISTRO_FAMILY) or family_pkgs.get('deb', [])
    install_system_packages(pkgs)
    if check_tool(tool_name) or _try_import(tool_name):
        _INSTALL_CACHE.add(tool_name)
        logger.info(f"Tool '{tool_name}' installed successfully")
        return True

    install_pip_packages(info.get('pip', []))
    if check_tool(tool_name) or _try_import(tool_name):
        _INSTALL_CACHE.add(tool_name)
        logger.info(f"Tool '{tool_name}' installed successfully")
        return True

    build_fn = info.get('build')
    if callable(build_fn):
        logger.info(f"Attempting source build for tool '{tool_name}'")
        try:
            build_fn()
        except Exception as e:
            logger.error(f"build for {tool_name} failed: {e}")
        if check_tool(tool_name) or _try_import(tool_name):
            _INSTALL_CACHE.add(tool_name)
            logger.info(f"Tool '{tool_name}' built successfully")
            return True

    if info.get('pip'):
        if _try_import(tool_name):
            _INSTALL_CACHE.add(tool_name)
            logger.info(f"Python module '{tool_name}' available after pip install")
            return True

    logger.error(f"Failed to install tool '{tool_name}'")
    return False


def ensure_python_module(module_name, pip_package=None):
    pip_pkg = pip_package or module_name
    try:
        __import__(module_name)
        return True
    except ImportError:
        pass
    logger.info(f"Python module '{module_name}' not found, installing via pip")
    return install_pip_packages([pip_pkg])
