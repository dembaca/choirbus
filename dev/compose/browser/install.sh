#!/usr/bin/env bash
# install.sh <command…>: Chromium for the browser test (#1810), by `<command…> playwright`, and a proof that it starts.
# run.sh calls it before there is any secret: what it says is shown as it is.
#
# Without --with-deps: ubuntu-latest has every library Chromium needs. apt only added fonts and newer versions, and
# in run 52868571229 it hung on its mirror until the phase's time was over, and no test ran. Should a library be
# missing one day, the start below names it.
# The download gets a second try. The two, 70 s each, and the start stay within run.sh's 3 minutes.
set -euo pipefail

for try in 1 2; do
    if timeout --kill-after=5s 70s "$@" playwright install --only-shell chromium; then
        exec timeout --kill-after=5s 20s "$@" python -c '
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    print("Chromium starts:", browser.version)
    browser.close()
'
    fi
    echo "the download of Chromium failed or took over 70 s (try $try of 2)"
done
exit 1
