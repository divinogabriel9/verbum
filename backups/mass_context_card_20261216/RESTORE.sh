#!/usr/bin/env bash
# Restores the Mass Info "This Mass" card to its pre-Simbang-Gabi-layout state
# (full-width card under the two-column row, SG picker in the right column).
# Run from repo root:  bash backups/mass_context_card_20261216/RESTORE.sh
#
# This overwrites templates/index.html and static/css/mw-wizard.css with the saved copies.
# Edits made to those files after 2026-12-16 will be lost — to keep them, instead:
#   1. In templates/index.html remove the <div class="mw-mass-info-split"> wrapper (keep the card inside it,
#      placed right after .flow-gospsalm-row) and drop the "mw-mass-context--compact" class.
#   2. In static/css/mw-wizard.css delete the "Mass Info — Simbang Gabi split" block.
# this_mass_card.html / this_mass_card.css hold the original card markup and styles for reference.
set -e
cd "$(git rev-parse --show-toplevel)"
cp "backups/mass_context_card_20261216/templates/index.html" "templates/index.html"
cp "backups/mass_context_card_20261216/static/css/mw-wizard.css" "static/css/mw-wizard.css"
echo 'Restored This Mass card layout from backups/mass_context_card_20261216'
