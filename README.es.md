[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# odsync

Pega la URL de una carpeta de OneDrive / SharePoint, elige un directorio local y mantenlos sincronizados.
CLI, interfaz de terminal y ventana. Cada URL puede alimentar varios directorios locales y tiene su propio servicio horario. Un solo archivo Python. Linux.

## Instalación

En Sunshine OS (desde el repositorio `[sunshine]`, una vez publicado allí):

    sudo pacman -S odsync

En Arch: descarga `PKGBUILD` y ejecuta `makepkg -si`. Desde el código fuente:

Requiere Python 3.11+. La ventana necesita PyQt6; la CLI y la TUI no necesitan nada más.

    git clone https://github.com/tak0dan/odsync && cd odsync
    ln -s "$PWD/odsync.py" ~/.local/bin/odsync

## Uso

    odsync login                  # iniciar sesión con el navegador
    odsync add URL DIR [DIR...]   # URL = lo que muestra la barra de direcciones del navegador
    odsync dirs N DIR [DIR...]    # reemplazar los directorios de la entrada N
    odsync enable N|all           # servicio horario (temporizador de usuario de systemd), uno por URL
    odsync disable N|all
    odsync sync                   # todo, en paralelo (o: odsync sync 1 3)
    odsync sync --dry-run
    odsync list | remove N | status
    odsync tui
    odsync gui

Al iniciar muestra el estado de cada inicio de sesión y ofrece volver a iniciar sesión cuando uno
ha caducado. Para iniciar sesión: el navegador termina en una página en blanco; copia su dirección
completa y pégala en odsync.

## Qué hace con tus archivos

- **En un solo sentido**: de la nube a local. Nunca sube ni cambia nada en línea.
- Nunca borra archivos locales, incluidos los eliminados en línea.
- Un archivo que editaste se conserva. Si además cambió en línea, la versión nueva se guarda
  junto a él como `name.remote.ext`.

## Carpetas en las que no puedes escribir

Cuando añades un directorio fuera de tu alcance (por ejemplo `/srv/share/docs`), odsync pide
permiso una vez, con lo que tenga esta máquina: polkit (`pkexec`, `run0`),
`sudo` o `doas` en el terminal, o una ventana de terminal abierta para el aviso de
`sudo`. Solo crea el directorio o añade una ACL para tu usuario; la sincronización nunca
se ejecuta como root.

## Inicio de sesión y almacenamiento

odsync usa el ID de aplicación público del
[cliente `onedrive` de abraunegg](https://github.com/abraunegg/onedrive) y pide
acceso de solo lectura. Si ese cliente ya tiene la sesión iniciada en tu máquina, se reutiliza su
inicio de sesión (sus archivos solo se leen, y ese inicio de sesión tiene el acceso que
le diste al cliente). Los tokens están en `~/.local/state/odsync/` (modo 0600), la lista
de carpetas en `~/.config/odsync/pairs.json`. Algunas organizaciones bloquean aplicaciones de terceros.

## Pruebas

    python3 test_odsync.py
