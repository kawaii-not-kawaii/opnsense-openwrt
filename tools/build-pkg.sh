#!/bin/sh

# Build a FreeBSD pkg for os-openwrt from the local source tree, without the
# opnsense/plugins tree. Run on OPNsense / FreeBSD. Name, version, comment and
# dependencies come from os-openwrt/Makefile so there is one place to edit them.
# (approach as in os-dslite's tools/build-pkg.sh)
#
# Output: os-openwrt/dist/os-openwrt-<version>.pkg
# Overrides: PKG_VERSION, PKG_ABI, PKG_ARCH, PKG_TIER, WORK_DIR, OUT_DIR.

set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "${SCRIPT_DIR}/.." && pwd)
PLUGIN_DIR="${REPO_ROOT}/os-openwrt"
SRC_DIR="${PLUGIN_DIR}/src"
MAKEFILE="${PLUGIN_DIR}/Makefile"

if ! command -v pkg >/dev/null 2>&1; then
    echo "ERROR: pkg command not found. Run this on OPNsense/FreeBSD." >&2
    exit 1
fi
if [ ! -f "${MAKEFILE}" ] || [ ! -d "${SRC_DIR}/opnsense" ] || [ ! -d "${SRC_DIR}/etc" ]; then
    echo "ERROR: plugin tree not found at ${PLUGIN_DIR}" >&2
    exit 1
fi

# Read a PLUGIN_* variable from the Makefile (plain "NAME=<tabs>value" lines).
mk_var() {
    sed -n "s/^$1=[[:blank:]]*//p" "${MAKEFILE}" | head -1 | sed 's/[[:blank:]]*$//'
}

PLUGIN_NAME=$(mk_var PLUGIN_NAME)
PLUGIN_VERSION=$(mk_var PLUGIN_VERSION)
PLUGIN_REVISION=$(mk_var PLUGIN_REVISION)
PLUGIN_COMMENT=$(mk_var PLUGIN_COMMENT)
PLUGIN_DEPENDS=$(mk_var PLUGIN_DEPENDS)
PLUGIN_MAINTAINER=$(mk_var PLUGIN_MAINTAINER)

if [ -z "${PLUGIN_NAME}" ] || [ -z "${PLUGIN_VERSION}" ]; then
    echo "ERROR: PLUGIN_NAME / PLUGIN_VERSION missing in ${MAKEFILE}" >&2
    exit 1
fi

PKG_NAME="os-${PLUGIN_NAME}"
PKG_VERSION="${PKG_VERSION:-${PLUGIN_VERSION}${PLUGIN_REVISION:+_${PLUGIN_REVISION}}}"
PKG_MAINTAINER="${PLUGIN_MAINTAINER}"
PKG_WWW="${PKG_WWW:-https://github.com/kawaii-not-kawaii/opnsense-openwrt}"
PKG_ORIGIN="${PKG_ORIGIN:-net/${PKG_NAME}}"
PKG_COMMENT="${PLUGIN_COMMENT}"

# OPNsense lists plugins from /usr/local/opnsense/version/<name> (JSON), see below.
PKG_TIER="${PKG_TIER:-4}"
PKG_ARCH="${PKG_ARCH:-$(uname -m)}"
PKG_ABI="${PKG_ABI:-$(sed -n 's/.*"product_abi": *"\([^"]*\)".*/\1/p' \
    /usr/local/opnsense/version/core 2>/dev/null | head -1)}"
PKG_HASH="${PKG_HASH:-$(git -C "${REPO_ROOT}" rev-parse --short=9 HEAD 2>/dev/null || true)}"
PKG_HASH="${PKG_HASH:-undefined}"

if [ -z "${PKG_ABI}" ]; then
    echo "ERROR: could not determine product_abi. Set PKG_ABI explicitly." >&2
    exit 1
fi

WORK_DIR="${WORK_DIR:-${PLUGIN_DIR}/.pkgbuild}"
STAGE_DIR="${WORK_DIR}/stage"
META_DIR="${WORK_DIR}/meta"
OUT_DIR="${OUT_DIR:-${PLUGIN_DIR}/dist}"

rm -rf "${WORK_DIR}"
mkdir -p "${STAGE_DIR}/usr/local/opnsense" "${STAGE_DIR}/usr/local/etc" "${META_DIR}" "${OUT_DIR}"

# Stage like the opnsense/plugins Makefile does: src/opnsense -> /usr/local/opnsense,
# src/etc -> /usr/local/etc.
tar -C "${SRC_DIR}/opnsense" -cf - . | tar -C "${STAGE_DIR}/usr/local/opnsense" -xf -
tar -C "${SRC_DIR}/etc" -cf - . | tar -C "${STAGE_DIR}/usr/local/etc" -xf -

# Backend scripts run through configd and must be executable.
if [ -d "${STAGE_DIR}/usr/local/opnsense/scripts" ]; then
    find "${STAGE_DIR}/usr/local/opnsense/scripts" -type f \( -name "*.py" -o -name "*.sh" -o -name "*.php" \) \
        -exec chmod 0555 {} \;
fi

mkdir -p "${STAGE_DIR}/usr/local/opnsense/version"
cat > "${STAGE_DIR}/usr/local/opnsense/version/${PLUGIN_NAME}" <<VERSION
{
    "product_abi": "${PKG_ABI}",
    "product_arch": "${PKG_ARCH}",
    "product_conflicts": "${PKG_NAME}-devel",
    "product_email": "${PKG_MAINTAINER}",
    "product_hash": "${PKG_HASH}",
    "product_id": "${PKG_NAME}",
    "product_name": "${PLUGIN_NAME}",
    "product_tier": "${PKG_TIER}",
    "product_version": "${PKG_VERSION}",
    "product_website": "${PKG_WWW}"
}
VERSION

(
    cd "${STAGE_DIR}"
    find usr/local \( -type f -o -type l \) -print | sort
) > "${META_DIR}/plist"

# Dependencies: resolve ${PLUGIN_PYTHON} (pyNN) from the installed python3 and
# take origin/version from the local package database so pkg can resolve them.
DEPS_UCL=""
if [ -n "${PLUGIN_DEPENDS}" ]; then
    PYTAG=$(/usr/local/bin/python3 -c 'import sys; print("py%d%d" % sys.version_info[:2])' 2>/dev/null || true)
    for dep in ${PLUGIN_DEPENDS}; do
        case "${dep}" in
        *'${PLUGIN_PYTHON}'*)
            if [ -z "${PYTAG}" ]; then
                echo "ERROR: cannot resolve \${PLUGIN_PYTHON} (no python3)." >&2
                exit 1
            fi
            dep=$(printf '%s' "${dep}" | sed "s/\${PLUGIN_PYTHON}/${PYTAG#py}/")
            dep="py${PYTAG#py}${dep#py${PYTAG#py}}"
            ;;
        esac
        info=$(pkg query '%o %v' "${dep}" 2>/dev/null || true)
        if [ -z "${info}" ]; then
            echo "WARNING: dependency ${dep} is not installed here; leaving it out of the manifest." >&2
            continue
        fi
        dep_origin=${info% *}
        dep_version=${info#* }
        DEPS_UCL="${DEPS_UCL}  \"${dep}\": { origin: \"${dep_origin}\", version: \"${dep_version}\" }
"
    done
fi

{
    cat <<UCL
name: "${PKG_NAME}"
version: "${PKG_VERSION}"
origin: "${PKG_ORIGIN}"
comment: "${PKG_COMMENT}"
maintainer: "${PKG_MAINTAINER}"
www: "${PKG_WWW}"
prefix: "/"
licenses: [ "BSD2CLAUSE" ]
desc: <<EOD
$(cat "${PLUGIN_DIR}/pkg-descr")
EOD
categories: [ "net" ]
UCL
    if [ -n "${DEPS_UCL}" ]; then
        printf 'deps: {\n%s}\n' "${DEPS_UCL}"
    fi
    cat <<'UCL'
scripts: {
  post-install: <<EOD
#!/bin/sh
# Pick up the new configd actions and drop the cached menu and ACL so the
# menu entry and page permissions appear without a reboot.
service configd restart >/dev/null 2>&1 || true
rm -f /tmp/opnsense_menu_cache.xml /tmp/opnsense_acl_cache.json /var/lib/php/tmp/opnsense_acl_cache.json >/dev/null 2>&1 || true
rm -rf /tmp/opnsense_*cache* >/dev/null 2>&1 || true
# Drop the compiled pages: Volt recompiles only a source newer than its
# compiled copy, and packaged files keep their commit time, which can be
# older than a page viewed before the upgrade.
rm -f /var/lib/php/cache/*_views_opnsense_openwrt_* >/dev/null 2>&1 || true
# Regenerate the syslog-ng config so the f_local_openwrt filter (the change
# log, SPEC section 10) takes effect: rebuild the template, restart syslog-ng.
/usr/local/sbin/configctl template reload OPNsense/Syslog >/dev/null 2>&1 || true
/usr/local/sbin/configctl syslog restart >/dev/null 2>&1 || true
EOD

  post-deinstall: <<EOD
#!/bin/sh
service configd restart >/dev/null 2>&1 || true
rm -f /tmp/opnsense_menu_cache.xml /tmp/opnsense_acl_cache.json /var/lib/php/tmp/opnsense_acl_cache.json >/dev/null 2>&1 || true
rm -rf /tmp/opnsense_*cache* >/dev/null 2>&1 || true
rm -f /var/lib/php/cache/*_views_opnsense_openwrt_* >/dev/null 2>&1 || true
/usr/local/sbin/configctl template reload OPNsense/Syslog >/dev/null 2>&1 || true
/usr/local/sbin/configctl syslog restart >/dev/null 2>&1 || true
EOD
}
UCL
} > "${META_DIR}/manifest.ucl"

pkg create \
    -M "${META_DIR}/manifest.ucl" \
    -r "${STAGE_DIR}" \
    -p "${META_DIR}/plist" \
    -o "${OUT_DIR}"

echo ""
echo "Package output directory: ${OUT_DIR}"
ls -1 "${OUT_DIR}" | sed 's/^/  - /'
