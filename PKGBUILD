# Maintainer: tak0dan
pkgname=odsync
pkgver=0.2.0
pkgrel=1
pkgdesc="Sync OneDrive and SharePoint folders into local directories by URL (CLI, TUI, GUI)"
arch=('any')
url="https://github.com/tak0dan/odsync"
license=('MIT')
depends=('python>=3.11' 'python-pyqt6' 'acl')
optdepends=('polkit: graphical password prompt' 'sudo: terminal password prompt' 'onedrive-abraunegg: reuse its existing sign-in' 'qt6-wayland: native Wayland window')
makedepends=('git')
source=("$pkgname::git+$url.git#tag=v$pkgver")
sha256sums=('SKIP')

check() {
  cd "$pkgname"
  python test_odsync.py
}

package() {
  cd "$pkgname"
  install -Dm755 odsync.py "$pkgdir/usr/bin/odsync"
  install -Dm644 assets/odsync.desktop "$pkgdir/usr/share/applications/odsync.desktop"
  install -Dm644 README.md "$pkgdir/usr/share/doc/$pkgname/README.md"
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
}
