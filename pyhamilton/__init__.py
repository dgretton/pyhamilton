"""
Pyhamilton
"""
import os
import shutil
from os.path import dirname, join, abspath
PACKAGE_PATH = abspath(dirname(__file__))
LAY_BACKUP_DIR = join(PACKAGE_PATH, 'LAY-BACKUP')
if not os.path.exists(LAY_BACKUP_DIR):
    os.mkdir(LAY_BACKUP_DIR)
OEM_STAR_PATH = join(PACKAGE_PATH, 'star-oem')
if not (os.path.exists(OEM_STAR_PATH)
		and os.path.exists(os.path.join(OEM_STAR_PATH, 'RunHSLExecutor.dll'))
		and os.path.exists(os.path.join(OEM_STAR_PATH, 'HSLHttp.dll'))):
    raise FileNotFoundError('pyhamilton requires .../site-packages/pyhamilton/STAR-OEM, distributed separately.')
OEM_LAY_PATH = join(OEM_STAR_PATH, 'VENUS_Method', 'STAR_OEM_Test.lay')
OEM_HSL_PATH = join(OEM_STAR_PATH, 'VENUS_Method', 'STAR_OEM_noFan.hsl')
OEM_RUN_EXE_PATH = 'C:\\Program Files (x86)\\HAMILTON\\Bin\\HxRun.exe'

from .interface import *
from .oemerr import *
from .liquid_handling_wrappers import *
from .devices import *
from .resources import *
from .liquid_class_db import *
from .consumables import *
from .ngs import *
from .liquid_classes import *



this_file_dir = os.path.dirname(os.path.abspath(__file__))
PACKAGE_DIR = os.path.abspath(os.path.join(this_file_dir))
LIBRARY_DIR = os.path.join(PACKAGE_DIR, 'library')
TEMPLATE_DIR = os.path.join(PACKAGE_DIR, 'templates/basic_template')
AI_TEMPLATE_DIR = os.path.join(PACKAGE_DIR, 'templates/ai_template')
EXE_DIR = os.path.join(os.path.expanduser("~"), '.pyhamilton', 'installers')

INSTALLER_RELEASE_BASE = 'https://github.com/dgretton/pyhamilton/releases/download/venus-installers-v1'
INSTALLERS = (
    ('Hamilton.HSLHttp.Library.Installer.Version.2.7.exe', '07714b101339b1c3049ea403fef5a57eb077ca1e4b986be35fc451202cc6ef14'),
    ('HSLJson.Library.v2.0.1.Installer.exe', 'f2ef48bd7a101f2a17821a80ffc8cb857e372adeedeff6881386872558b912fa'),
    ('Install.LiquidClassLibrary.V1.1.1.exe', '76cdfc7f8e1a51fa414d1cb7e91d60cbaf558b1c50179681d5d0cb8b265beadc'),
    ('InstallHHSLibrary_V4.4.exe', 'b52d8c6e03a48bc115789e0d3ce16c75c9e1c66881540fae5c94d88f1495c358'),
    ('Hamilton.pH.Module.v2.2.exe', '3d76530c218a4d224846e52555a00295e55a72b2b835509a1de5b4d6dea949c7'),
    ('Hamilton.driver.for.Inheco.ODTC.v1.7.exe', '0e7c753ac7e048ab4831644099eb38ddc1b91840807f5dec317eca2ef9f5ba07'),
    ('Setup.for.Hamilton.Centrifuge.v2.0.exe', '0a6aca68ad95718478988fac252f91a027cb7db92478ecbd8ab4cda509dd3c4f'),
    ('Hamilton.MPE.HSL.Driver.msi', '1047027309717e7300607a9e55a5c5414cc1adb11da0a66958369fa89a97b038'),
)

exe_http = os.path.join(EXE_DIR, 'Hamilton.HSLHttp.Library.Installer.Version.2.7.exe')
exe_json = os.path.join(EXE_DIR, 'HSLJson.Library.v2.0.1.Installer.exe')
exe_pH = os.path.join(EXE_DIR, 'Hamilton.pH.Module.v2.2.exe')
exe_mpe = os.path.join(EXE_DIR, 'Hamilton.MPE.HSL.Driver.msi')


def _sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def download_installers(dest_dir=None, base_url=INSTALLER_RELEASE_BASE):
    """Download and SHA-256 verify all Hamilton VENUS library/driver installers from GitHub Releases."""
    import urllib.request

    target_dir = os.path.abspath(dest_dir or EXE_DIR)
    os.makedirs(target_dir, exist_ok=True)
    paths = []
    for filename, expected_sha256 in INSTALLERS:
        dst = os.path.join(target_dir, filename)
        if os.path.isfile(dst) and _sha256_file(dst) == expected_sha256:
            print(f"Cached (verified): {filename}")
            paths.append(dst)
            continue
        url = f"{base_url.rstrip('/')}/{filename}"
        part = dst + '.part'
        print(f"Downloading {filename} ...")
        try:
            urllib.request.urlretrieve(url, part)
            actual = _sha256_file(part)
            if actual != expected_sha256:
                raise RuntimeError(
                    f"SHA-256 mismatch for {filename}: expected {expected_sha256}, got {actual}"
                )
            os.replace(part, dst)
        finally:
            if os.path.exists(part):
                os.remove(part)
        paths.append(dst)
    return paths


def full_paths_list(directory_abs_path):
    list_files = os.listdir(directory_abs_path)
    list_file_paths = [directory_abs_path + '\\' + file for file in list_files]
    return list_file_paths

def recursive_copy(source_dir, target_dir):
    source_list = full_paths_list(source_dir)
    for file in source_list:
        if os.path.isfile(file):
            target_file = os.path.join(target_dir, os.path.basename(file))
            if not os.path.exists(target_file):
                shutil.copy(file, target_file)
        if os.path.isdir(file):
            target_subdir = os.path.join(target_dir, os.path.basename(file))
            if not os.path.exists(target_subdir):
                os.mkdir(target_subdir)
            recursive_copy(file, target_subdir)


def autoconfig():
    input("""\n This tool automatically configures your PyHamilton installation by downloading and launching
the Hamilton VENUS library/driver installers and copying library files from pyhamilton/library
into C:/Program Files (x86)/HAMILTON/Library. It is recommended you back up your Hamilton installation
folder in the rare event of a file overwrite. Press enter to continue, or press ctrl+c to cancel the
installation process.""")
    installer_paths = download_installers()

    # Copy bundled library files (including ASWStandard) first, since device installers
    # such as Inheco ODTC and Hamilton pH Module check for ASWStandard during setup.
    hamilton_lib_dir = os.path.abspath('C:/Program Files (x86)/HAMILTON/Library')
    os.makedirs(hamilton_lib_dir, exist_ok=True)
    print("Copying files to Hamilton library")
    print(LIBRARY_DIR)
    recursive_copy(LIBRARY_DIR, hamilton_lib_dir)

    for file_path in installer_paths:
        os.startfile(file_path)

    print("Configuration completed")

    user_home = os.path.expanduser("~")
    config_dir = os.path.join(user_home, ".pyhamilton")
    os.makedirs(config_dir, exist_ok=True)

    source_defaults_path = os.path.join(PACKAGE_DIR, "defaults", "defaults.json")
    target_defaults_path = os.path.join(config_dir, "defaults.json")

    if not os.path.exists(source_defaults_path):
        print(f"ERROR: Could not find source defaults file at: {source_defaults_path}")
    else:
        shutil.copyfile(source_defaults_path, target_defaults_path)
        print(f"Copied default config to: {target_defaults_path}")

    print("Configuration completed")




def create_project():
    current_dir = os.path.abspath(os.getcwd())
    print("Creating project template")
    recursive_copy(TEMPLATE_DIR, current_dir)

def create_ai_project():
    current_dir = os.path.abspath(os.getcwd())
    print("Creating AI assistant project template")
    recursive_copy(AI_TEMPLATE_DIR, current_dir)