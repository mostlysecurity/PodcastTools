# Tools we use for the Mostly Security Podcast
Our basic tools for Workflow:
* [Facetime](https://apps.apple.com/us/app/facetime/id1110145091) for our remote comms
* [Piezo](https://rogueamoeba.com/piezo/) for recording the Facetime calls (mostly for backup)
* [QuickTime](https://support.apple.com/downloads/quicktime) for recording individual audio feeds (also mostly for backup)
* [Audio Hijack](https://rogueamoeba.com/audiohijack/) for the main individual audio feeds
* [CastSnip Editor](https://castsnip.com/editor) for combining and editing, plus all the fancy ID3 tags and chapter markers, etc. This is a custom app Jon and I co-developed, and it has essentially replaced [Ferrite](https://www.wooji-juice.com/products/ferrite/) and [Forecast](https://overcast.fm/forecast)
* [Libsyn](https://www.libsyn.com/) for hosting the podcast 
* [GitHub](https://www.github.com/mostlysecurity) for hosting any tools we build
* [Cloudflare](https://www.cloudflare.com/) for hosting the [Mostly Security](https://mostlysecurity.com) homepage

# Tools

### pullmetadata.py
No longer part of our workflow: this is now built into [CastSnip Editor](https://castsnip.com/editor). It extracts the ID3 tags (titles, chapters, urls, etc) from the podcast MP3 and outputs JSON, Markdown or HTML, which saved us some hand editing of the Libsyn blog page. The script is still here because `posttobsky.py` uses it to read the chapters.
