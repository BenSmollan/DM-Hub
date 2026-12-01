#!/usr/bin/env bash
# Double-click this file once (in Finder) to install DM Copilot as a Mac app.
# Afterwards, open "DM Copilot" from Applications, Launchpad or the Dock — no Terminal needed.
cd "$(dirname "$0")"
bash mac/install.sh
status=$?
echo
if [ $status -eq 0 ]; then
  echo "All done. You can close this window."
else
  echo "Something went wrong (see the messages above). Send them to whoever helps you with DM Copilot."
fi
read -n 1 -s -r -p "Press any key to close…"
