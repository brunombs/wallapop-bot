#!/bin/sh
# Translation catalogs. Needs babel (requirements-dev.txt).
#   scripts/traducoes.sh atualizar   extract texts from the code into the .po files
#   scripts/traducoes.sh compilar    build the .mo files used by the panel
set -eu
cd "$(dirname "$0")/.."

pybabel="${PYBABEL:-pybabel}"
[ -x .venv/bin/pybabel ] && pybabel=.venv/bin/pybabel
pot=app/locale/messages.pot

case "${1:-}" in
    atualizar)
        "$pybabel" extract -F scripts/babel.cfg --no-location --sort-output --omit-header -o "$pot" app
        for idioma in es pt_BR en; do
            if [ -f "app/locale/$idioma/LC_MESSAGES/messages.po" ]; then
                "$pybabel" update -i "$pot" -d app/locale -l "$idioma" \
                    --no-fuzzy-matching --ignore-obsolete
            else
                "$pybabel" init -i "$pot" -d app/locale -l "$idioma"
                # Babel would ask for three CLDR forms in some languages; two cover them.
                po="app/locale/$idioma/LC_MESSAGES/messages.po"
                sed -i.bak 's/^"Plural-Forms: .*/"Plural-Forms: nplurals=2; plural=(n != 1);\\n"/' "$po"
                rm "$po.bak"
            fi
        done
        rm "$pot"
        ;;
    compilar)
        "$pybabel" compile -d app/locale
        ;;
    *)
        echo "uso: $0 atualizar|compilar" >&2
        exit 1
        ;;
esac
