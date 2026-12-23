[English](README.md) | [Українська](README.uk.md) | [Español](README.es.md) | [Français](README.fr.md)

# odsync

Collez l'URL d'un dossier OneDrive / SharePoint, choisissez un répertoire local et gardez-les synchronisés.
CLI, interface en terminal et fenêtre. Chaque URL peut alimenter plusieurs répertoires locaux et a son propre service horaire. Un seul fichier Python. Linux.

## Installation

Sur Sunshine OS (depuis le dépôt `[sunshine]`, une fois publié là) :

    sudo pacman -S odsync

Sur Arch : téléchargez `PKGBUILD` et exécutez `makepkg -si`. Depuis les sources :

Nécessite Python 3.11+. La fenêtre nécessite PyQt6 ; la CLI et la TUI n'ont besoin de rien d'autre.

    git clone https://github.com/tak0dan/odsync && cd odsync
    ln -s "$PWD/odsync.py" ~/.local/bin/odsync

## Utilisation

    odsync login                  # se connecter avec le navigateur
    odsync add URL DIR [DIR...]   # URL = ce qu'affiche la barre d'adresse du navigateur
    odsync dirs N DIR [DIR...]    # remplacer les répertoires de l'entrée N
    odsync enable N|all           # service horaire (minuteur utilisateur systemd), un par URL
    odsync disable N|all
    odsync sync                   # tout, en parallèle (ou : odsync sync 1 3)
    odsync sync --dry-run
    odsync list | remove N | status
    odsync tui
    odsync gui

Au démarrage, il affiche l'état de chaque connexion et propose de se reconnecter lorsqu'une
a expiré. Connexion : le navigateur finit sur une page blanche ; copiez son adresse complète
et collez-la dans odsync.

## Ce qu'il fait de vos fichiers

- **À sens unique** : du en ligne vers le local. Il ne téléverse ni ne modifie jamais rien en ligne.
- Il ne supprime jamais de fichiers locaux, y compris ceux supprimés en ligne.
- Un fichier que vous avez modifié reste. S'il a aussi changé en ligne, la nouvelle version est enregistrée
  à côté sous le nom `name.remote.ext`.

## Dossiers dans lesquels vous ne pouvez pas écrire

Quand vous ajoutez un répertoire hors de votre portée (par exemple `/srv/share/docs`), odsync demande
l'autorisation une fois, avec ce dont cette machine dispose : polkit (`pkexec`, `run0`),
`sudo` ou `doas` dans le terminal, ou une fenêtre de terminal ouverte pour l'invite
`sudo`. Il se contente de créer le répertoire ou d'ajouter une ACL pour votre utilisateur ; la synchronisation ne
s'exécute jamais en tant que root.

## Connexion et stockage

odsync utilise l'identifiant d'application public du
[client `onedrive` d'abraunegg](https://github.com/abraunegg/onedrive) et demande
un accès en lecture seule. Si ce client est déjà connecté sur votre machine, sa
connexion est réutilisée (ses fichiers sont seulement lus, et cette connexion a l'accès que
vous avez donné au client). Les jetons sont dans `~/.local/state/odsync/` (mode 0600), la liste
des dossiers dans `~/.config/odsync/pairs.json`. Certaines organisations bloquent les applications tierces.

## Test

    python3 test_odsync.py
