#!/usr/bin/env python
# -*- coding: utf-8 -*-

import html
import json
from argparse import ArgumentParser
from typing import Any

import mutagen
from mutagen import id3


__version__ = '1.1.0'


TEXT_FRAMES = (id3.TALB, id3.TPE1, id3.TPE2, id3.TPE3,
               id3.TIT1, id3.TIT2, id3.TIT3,
               id3.TENC, id3.TLEN, id3.COMM, id3.USLT)
TIMESTAMP_FRAMES = (id3.TDRC, id3.TYER)


class PodcastMetadata:
    def __init__(self, inputfile: str):
        self.inputfile = inputfile

    @staticmethod
    def extractText(d) -> str:
        # USLT.text is a plain str; TXxx frames have a list. Handle both.
        if isinstance(d.text, str):
            return d.text
        return " / ".join(str(v) for v in d.text)

    @staticmethod
    def isText(d) -> bool:
        return isinstance(d, TEXT_FRAMES)

    @staticmethod
    def extractTimestamp(d) -> str:
        return d.text[0].get_text()

    @staticmethod
    def isTimestamp(d) -> bool:
        return isinstance(d, TIMESTAMP_FRAMES)

    @staticmethod
    def extractURL(wxxx) -> str:
        return wxxx.url

    @staticmethod
    def extractChapterTOC(ctoc):
        return list(ctoc.child_element_ids)

    def appendChapterData(self, chap, chapdata: dict) -> dict:
        ch: dict[str, Any] = {
            'start_time': chap.start_time,
            'end_time': chap.end_time,
            'start_offset': chap.start_offset,
            'end_offset': chap.end_offset,
        }

        for frame_key, frame in chap.sub_frames.items():
            if frame_key == 'TIT2':
                ch['text'] = self.extractText(frame)
            elif frame_key.startswith('WXXX') and 'url' not in ch:
                ch['url'] = self.extractURL(frame)
            else:
                ch[frame_key] = "unknown type: {}".format(type(frame).__name__)

        chapdata[chap.element_id] = ch
        return chapdata

    def extractMetadata(self) -> dict:
        mp3 = mutagen.File(self.inputfile)
        if mp3 is None or mp3.tags is None:
            raise ValueError("No ID3 tags found in {}".format(self.inputfile))

        metadata: dict[str, Any] = {'CHAP': {}}
        for key in mp3.keys():
            for d in mp3.tags.getall(key):
                if self.isText(d):
                    metadata[type(d).__name__] = self.extractText(d)
                elif self.isTimestamp(d):
                    metadata[type(d).__name__] = self.extractTimestamp(d)
                elif isinstance(d, id3.CTOC):
                    metadata['CTOC'] = self.extractChapterTOC(d)
                elif isinstance(d, id3.CHAP):
                    metadata['CHAP'] = self.appendChapterData(d, metadata['CHAP'])
                elif isinstance(d, id3.APIC):
                    metadata['APIC'] = "Has Image Data"
                else:
                    metadata[type(d).__name__] = "Unknown type, fixme"
        return metadata


def getStartTime(starttime) -> str:
    millis = int(starttime)
    seconds = int((millis / 1000) % 60)
    minutes = int((millis / (1000 * 60)) % 60)
    hours = int((millis / (1000 * 60 * 60)) % 24)
    if hours > 0:
        return "%d:%02d:%02d" % (hours, minutes, seconds)
    return "%d:%02d" % (minutes, seconds)


def _ordered_chapters(metadata: dict) -> list[dict]:
    chap = metadata.get('CHAP', {})
    toc = metadata.get('CTOC')
    if toc:
        return [chap[cid] for cid in toc if cid in chap]
    return list(chap.values())


def createMarkdown(metadata: dict, showtime: bool = False) -> str:
    lines = ["", metadata.get('USLT', ''), ""]
    for ch in _ordered_chapters(metadata):
        st = ""
        std = ""
        if showtime and ch.get('start_time') is not None:
            st = getStartTime(ch.get('start_time'))
            std = " - "
        text = ch.get('text', '')
        url = ch.get('url')
        if url:
            lines.append("{}{}[{}]({})".format(st, std, text, url))
        else:
            lines.append("{}{}{}".format(st, std, text))
    lines.append("")
    return "\n".join(lines)


def createHTML(metadata: dict, showtime: bool = False) -> str:
    lines = ["", "<p>{}</p>".format(html.escape(metadata.get('USLT', '')))]
    chapters = _ordered_chapters(metadata)
    if chapters:
        lines.append("<ul>")
        for ch in chapters:
            st = ""
            std = ""
            if showtime and ch.get('start_time') is not None:
                st = html.escape(getStartTime(ch.get('start_time')))
                std = " - "
            text = html.escape(ch.get('text', ''))
            url = ch.get('url')
            if url:
                lines.append('<li>{}{}<a href="{}" target="_blank">{}</a></li>'.format(
                    st, std, html.escape(url, quote=True), text))
            else:
                lines.append('<li>{}{}{}</li>'.format(st, std, text))
        lines.append("</ul>")
    return "\n".join(lines)


def createJSON(metadata: dict, showtime: bool = False) -> str:
    return json.dumps(metadata, indent=2)


FORMATTERS = {
    'JSON': createJSON,
    'MD': createMarkdown,
    'HTML': createHTML,
}


def parseCommandLine() -> int:
    description = (
        'Script to pull the metadata out of a Podcast and format it.\n'
        '--------------------------------------------------------------\n'
    )
    parser = ArgumentParser(description=description)
    parser.add_argument('-v', '--version', action='version',
                        version='Version: {}'.format(__version__))
    parser.add_argument('-i', '--inputfile', required=True,
                        help='Specify the podcast file to extract')
    parser.add_argument('-s', '--showtime', action='store_true',
                        help='Display the start time of each segment')
    parser.add_argument('-o', '--output', default='HTML',
                        type=lambda s: s.upper(),
                        choices=list(FORMATTERS.keys()),
                        help='Output format: JSON, MD, HTML (default: HTML)')
    parser.add_argument('-d', '--debug', action='store_true',
                        help='Prints extra stuff to stdout')

    args = parser.parse_args()

    podcast = PodcastMetadata(args.inputfile)
    metadata = podcast.extractMetadata()

    print(FORMATTERS[args.output](metadata, showtime=args.showtime))
    return 0


def main() -> int:
    try:
        return parseCommandLine()
    except KeyboardInterrupt:
        print("\nCancelling...\n")
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
