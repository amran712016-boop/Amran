#!/bin/bash
# Installs packages on a machine of GitHub's. The server it takes them from sometimes does not answer: then another is asked.
for i in 1 2 3 4; do
    sudo timeout 90 apt-get -o Acquire::http::Timeout=15 -o DPkg::Lock::Timeout=60 install -y -q "$@" > /tmp/packages.txt 2>&1 && exit 0
    echo "try $i: $(tail -2 /tmp/packages.txt)"
    sudo sed -i '/azure/d' /etc/apt/apt-mirrors.txt
    sudo timeout 60 apt-get update -q > /dev/null 2>&1
done
exit 1
