#!/bin/sh

if echo "$HOME" | grep -q "wuehler"; then
    fname="$HOME/Podcast/mostlysecurity${1}.mp3"
else
    fname="$HOME/mostlysecurity/finals/mostlysecurity${1}.mp3"
fi

./pullmetadata.py -i "$fname" -o JSON | python -c '
import json, sys
m = json.load(sys.stdin)
toc = m.get("CTOC") or list(m.get("CHAP", {}).keys())
for cid in toc:
    ch = m.get("CHAP", {}).get(cid, {})
    if "text" in ch:
        print(ch["text"])
'
