#!/usr/bin/env python
# -*- coding: utf-8 -*-

# Adapted from https://github.com/bluesky-social/cookbook/blob/main/python-bsky-post/create_bsky_post.py

import os
import sys
import ipaddress
import json
import re
from argparse import ArgumentParser as ArgParser
from typing import Dict, List
from datetime import datetime, timezone
from urllib.parse import urljoin
import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from pullmetadata import PodcastMetadata

__version__ = '1.0.0'
debug:bool = False
configfile:str = ""
inputfile:str = ""
title:str = ""
episode:int = 0
podcasturl:str = ""
useragent:str = "MostlySecurityBot/1.0 (https://mostlysecurity.com/; podcast@mostlysecurity.com)"
timeout = (5, 30)  # (connect, read) seconds, used for every HTTP request
max_image_bytes = 1000000  # limit from the Bluesky embed lexicons


def is_public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return (getattr(ip, "ipv4_mapped", None) or ip).is_global


class PublicOnlyMixin:
    """Refuses non-public peers once connected, before any request is sent.

    Checking the live socket covers redirects and DNS rebinding too.
    """
    def _new_conn(self):
        sock = super()._new_conn()
        address = sock.getpeername()[0]
        if not is_public_address(address):
            sock.close()
            raise ValueError(f"refusing to fetch from non-public address {address} ({self.host})")
        return sock


class PublicHTTPConnection(PublicOnlyMixin, HTTPConnection):
    pass


class PublicHTTPSConnection(PublicOnlyMixin, HTTPSConnection):
    pass


class PublicHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = PublicHTTPConnection


class PublicHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = PublicHTTPSConnection


class PublicOnlyAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            "http": PublicHTTPConnectionPool,
            "https": PublicHTTPSConnectionPool,
        }


def image_mimetype(data: bytes):
    """Returns the image type based on the content, or None if it isn't a supported image"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class BlueskyPostBot:
    def __init__(self, configfile):
        self.configfile = configfile
        self.http = requests.Session()
        self.http.headers["User-Agent"] = useragent
        # for pages and images we don't control: public addresses only
        self.web = requests.Session()
        self.web.headers["User-Agent"] = useragent
        self.web.trust_env = False  # a proxy would bypass the address check
        self.web.mount("http://", PublicOnlyAdapter())
        self.web.mount("https://", PublicOnlyAdapter())

    def bsky_login_session(self, pds_url: str, handle: str, password: str) -> Dict:
        resp = self.http.post(
            pds_url + "/xrpc/com.atproto.server.createSession",
            json={"identifier": handle, "password": password},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()


    def parse_mentions(self, text: str) -> List[Dict]:
        spans = []
        # regex based on: https://atproto.com/specs/handle#handle-identifier-syntax
        mention_regex = rb"[$|\W](@([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)"
        text_bytes = text.encode("UTF-8")
        for m in re.finditer(mention_regex, text_bytes):
            spans.append(
                {
                    "start": m.start(1),
                    "end": m.end(1),
                    "handle": m.group(1)[1:].decode("UTF-8"),
                }
            )
        return spans


    def parse_urls(self, text: str) -> List[Dict]:
        spans = []
        # partial/naive URL regex based on: https://stackoverflow.com/a/3809435
        # tweaked to disallow some training punctuation
        url_regex = rb"[$|\W](https?:\/\/(www\.)?[-a-zA-Z0-9@:%._\+~#=]{1,256}\.[a-zA-Z0-9()]{1,6}\b([-a-zA-Z0-9()@:%_\+.~#?&//=]*[-a-zA-Z0-9@%_\+~#//=])?)"
        text_bytes = text.encode("UTF-8")
        for m in re.finditer(url_regex, text_bytes):
            spans.append(
                {
                    "start": m.start(1),
                    "end": m.end(1),
                    "url": m.group(1).decode("UTF-8"),
                }
            )
        return spans


    def parse_facets(self, pds_url: str, text: str) -> List[Dict]:
        """
        parses post text and returns a list of app.bsky.richtext.facet objects for any mentions (@handle.example.com) or URLs (https://example.com)

        indexing must work with UTF-8 encoded bytestring offsets, not regular unicode string offsets, to match Bluesky API expectations
        """
        facets = []
        for m in self.parse_mentions(text):
            resp = self.http.get(
                pds_url + "/xrpc/com.atproto.identity.resolveHandle",
                params={"handle": m["handle"]},
                timeout=timeout,
            )
            # if handle couldn't be resolved, just skip it! will be text in the post
            if not resp.ok:
                continue
            did = resp.json()["did"]
            facets.append(
                {
                    "index": {
                        "byteStart": m["start"],
                        "byteEnd": m["end"],
                    },
                    "features": [{"$type": "app.bsky.richtext.facet#mention", "did": did}],
                }
            )
        for u in self.parse_urls(text):
            facets.append(
                {
                    "index": {
                        "byteStart": u["start"],
                        "byteEnd": u["end"],
                    },
                    "features": [
                        {
                            "$type": "app.bsky.richtext.facet#link",
                            # NOTE: URI ("I") not URL ("L")
                            "uri": u["url"],
                        }
                    ],
                }
            )
        return facets


    def parse_uri(self, uri: str) -> Dict:
        if uri.startswith("at://"):
            repo, collection, rkey = uri.split("/")[2:5]
            return {"repo": repo, "collection": collection, "rkey": rkey}
        elif uri.startswith("https://bsky.app/"):
            repo, collection, rkey = uri.split("/")[4:7]
            if collection == "post":
                collection = "app.bsky.feed.post"
            elif collection == "lists":
                collection = "app.bsky.graph.list"
            elif collection == "feed":
                collection = "app.bsky.feed.generator"
            return {"repo": repo, "collection": collection, "rkey": rkey}
        else:
            raise Exception("unhandled URI format: " + uri)


    def get_reply_refs(self, pds_url: str, parent_uri: str) -> Dict:
        uri_parts = self.parse_uri(parent_uri)
        resp = self.http.get(
            pds_url + "/xrpc/com.atproto.repo.getRecord",
            params=uri_parts,
            timeout=timeout,
        )
        resp.raise_for_status()
        parent = resp.json()
        root = parent
        parent_reply = parent["value"].get("reply")
        if parent_reply is not None:
            root_uri = parent_reply["root"]["uri"]
            root_repo, root_collection, root_rkey = root_uri.split("/")[2:5]
            resp = self.http.get(
                pds_url + "/xrpc/com.atproto.repo.getRecord",
                params={
                    "repo": root_repo,
                    "collection": root_collection,
                    "rkey": root_rkey,
                },
                timeout=timeout,
            )
            resp.raise_for_status()
            root = resp.json()

        return {
            "root": {
                "uri": root["uri"],
                "cid": root["cid"],
            },
            "parent": {
                "uri": parent["uri"],
                "cid": parent["cid"],
            },
        }


    def upload_file(self, pds_url, access_token, img_bytes) -> Dict:
        mimetype = image_mimetype(img_bytes) or "application/octet-stream"

        # WARNING: a non-naive implementation would strip EXIF metadata from JPEG files here by default
        resp = self.http.post(
            pds_url + "/xrpc/com.atproto.repo.uploadBlob",
            headers={
                "Content-Type": mimetype,
                "Authorization": "Bearer " + access_token,
            },
            data=img_bytes,
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()["blob"]


    def upload_images(self, pds_url: str, access_token: str, image_paths: List[str], alt_text: str ) -> Dict:
        images = []
        for ip in image_paths:
            with open(ip, "rb") as f:
                img_bytes = f.read()
            # this size limit specified in the app.bsky.embed.images lexicon
            if len(img_bytes) > max_image_bytes:
                raise Exception(
                    f"image file size too large. {max_image_bytes} bytes maximum, got: {len(img_bytes)}"
                )
            blob = self.upload_file(pds_url, access_token, img_bytes)
            images.append({"alt": alt_text or "", "image": blob})
        return {
            "$type": "app.bsky.embed.images",
            "images": images,
        }


    def fetch_image(self, url: str) -> bytes:
        with self.web.get(url, timeout=timeout, stream=True) as resp:
            resp.raise_for_status()
            data = b""
            for chunk in resp.iter_content(65536):
                data += chunk
                if len(data) > max_image_bytes:
                    raise ValueError(f"image is larger than {max_image_bytes} bytes")
        if not image_mimetype(data):
            raise ValueError("not a supported image")
        return data


    def fetch_embed_url_card(self, pds_url: str, access_token: str, url: str) -> Dict:
        # the required fields for an embed card
        card = {
            "uri": url,
            "title": "",
            "description": "",
        }

        # fetch the HTML
        resp = self.web.get(url, timeout=timeout)
        resp.raise_for_status()
        # resp.text assumes ISO-8859-1 when the server names no charset, so let bs4 detect it
        declared = "charset" in resp.headers.get("Content-Type", "").lower()
        soup = BeautifulSoup(resp.content, "html.parser", from_encoding=resp.encoding if declared else None)

        title_tag = soup.find("meta", property="og:title")
        if title_tag:
            card["title"] = title_tag["content"]

        description_tag = soup.find("meta", property="og:description")
        if description_tag:
            card["description"] = description_tag["content"]

        image_tag = soup.find("meta", property="og:image")
        if image_tag:
            img_url = urljoin(resp.url, image_tag["content"])
            try:
                img_bytes = self.fetch_image(img_url)
            except (requests.RequestException, ValueError) as e:
                print(f"skipping preview image {img_url}: {e}", file=sys.stderr)
            else:
                card["thumb"] = self.upload_file(pds_url, access_token, img_bytes)

        return {
            "$type": "app.bsky.embed.external",
            "external": card,
        }


    def get_embed_ref(self, pds_url: str, ref_uri: str) -> Dict:
        uri_parts = self.parse_uri(ref_uri)
        resp = self.http.get(
            pds_url + "/xrpc/com.atproto.repo.getRecord",
            params=uri_parts,
            timeout=timeout,
        )
        resp.raise_for_status()
        record = resp.json()

        return {
            "$type": "app.bsky.embed.record",
            "record": {
                "uri": record["uri"],
                "cid": record["cid"],
            },
        }


    # def try_just_text(self, text):
        # post["text"] = f"{text} - {link}"
        # if len(post["text"]) > 0:
        #     facets = self.parse_facets(pds_url, post["text"])
        #     if facets:
        #         post["facets"] = facets
        # resp = requests.post(
        #     pds_url + "/xrpc/com.atproto.repo.createRecord",
        #     headers={"Authorization": "Bearer " + session["accessJwt"], 'User-Agent': useragent},
        #     json={
        #         "repo": session["did"],
        #         "collection": "app.bsky.feed.post",
        #         "record": post,
        #     },
        # )


    def create_post(self, text, link=None, useimage=True):
        load_dotenv(self.configfile, override=True)
        pds_url=os.environ.get("ATP_PDS_HOST") or "https://bsky.social"
        handle=os.environ.get("ATP_AUTH_HANDLE")
        password=os.environ.get("ATP_AUTH_PASSWORD")
        if not handle or not password:
            print("Need handle and password. Set ATP_AUTH_HANDLE and ATP_AUTH_PASSWORD.", file=sys.stderr)
            sys.exit(1)

        session = self.bsky_login_session(pds_url, handle, password)

        # trailing "Z" is preferred over "+00:00"
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        # these are the required fields which every post must include
        post = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "createdAt": now,
        }

        # parse out mentions and URLs as "facets"
        if len(text) > 0:
            facets = self.parse_facets(pds_url, post["text"])
            if facets:
                post["facets"] = facets

        if link and useimage:
            try: 
                post["embed"] = self.fetch_embed_url_card(pds_url, session["accessJwt"], link)
            except Exception as e:
                print(f"embed: {e}")
                post["text"] = f"{text} - {link}"
                if len(post["text"]) > 0:
                    facets = self.parse_facets(pds_url, post["text"])
                    if facets:
                        post["facets"] = facets
        elif link and not useimage:
            post["text"] = f"{text} - {link}"
            if len(post["text"]) > 0:
                facets = self.parse_facets(pds_url, post["text"])
                if facets:
                    post["facets"] = facets

        print("creating post:", file=sys.stderr)
        print(json.dumps(post, indent=2), file=sys.stderr)

        resp = self.http.post(
            pds_url + "/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": "Bearer " + session["accessJwt"]},
            json={
                "repo": session["did"],
                "collection": "app.bsky.feed.post",
                "record": post,
            },
            timeout=timeout,
        )

        if not resp.ok:
            print(f"createRecord response {resp.status_code}: {resp.text}", file=sys.stderr)
            # retry once with a plain link; a second failure is an error
            if link and useimage:
                print("Trying again without images", file=sys.stderr)
                self.create_post(text, link, useimage=False)
                return
            resp.raise_for_status()

        print("createRecord response:", file=sys.stderr)
        print(json.dumps(resp.json(), indent=2))

# def parseCommandLine_old():
#     parser = ArgParser(description="bsky.app post upload example script")
#     parser.add_argument(
#         "--pds-url", default=os.environ.get("ATP_PDS_HOST") or "https://bsky.social"
#     )
#     parser.add_argument("--handle", default=os.environ.get("ATP_AUTH_HANDLE"))
#     parser.add_argument("--password", default=os.environ.get("ATP_AUTH_PASSWORD"))
#     parser.add_argument("text", default="")
#     parser.add_argument("--image", action="append")
#     parser.add_argument("--alt-text")
#     parser.add_argument("--lang", action="append")
#     parser.add_argument("--reply-to")
#     parser.add_argument("--embed-url")
#     parser.add_argument("--embed-ref")
#     args = parser.parse_args()
#     if not (args.handle and args.password):
#         print("both handle and password are required", file=sys.stderr)
#         sys.exit(-1)
#     if args.image and len(args.image) > 4:
#         print("at most 4 images per post", file=sys.stderr)
#         sys.exit(-1)

#     return args



def version():
    print("Version: {}".format(__version__))

def postToBsky(bskybot, text, url):
    if debug:
        print(f"Text: {text}")
        print(f"URL : {url}")
    else:
        bskybot.create_post(text, url)

def postMetadata(bskybot, metadata: dict):
    global title
    # Create Chapter Posts
    ctoc = metadata['CTOC']
    chap = metadata['CHAP']
    for i in ctoc:
        ch = chap[i]
        if ch.get('url'):
            postToBsky(bskybot, ch['text'], ch['url'])
    # Create podcast post
    if len(title) <= 0:
        title = metadata['TIT2']


def parseCommandLine():
    global debug, configfile, inputfile, title, episode, podcasturl
    description = (
            'Script to pull the metadata out of a Podcast '
            'and format it.\n'
            '---------------------------------------------'
            '-----------------------------\n'
            )
    parser = ArgParser(description=description)
    parser.add_argument('-v', '--version', action='store_true', help='Show version numbers and exit')
    parser.add_argument('-c', '--configfile', help='Config file, default config.env')
    parser.add_argument('-i', '--inputfile', help='Specify the podcast file to extract')
    parser.add_argument('-t', '--title', help='Podcast Title for posting')
    parser.add_argument('-e', '--episode', type=int, help='Episode number')
    parser.add_argument('-p', '--podcasturl', help='URL to podcast for posting to bluesky')
    parser.add_argument('-d', '--debug', action='store_true', help='Prints extra stuff to stdout')
    
    options = parser.parse_args()
    if isinstance(options, tuple):
        args = options[0]
    else:
        args = options
    del options

    if args.version:
        version()
    
    if args.debug:
        debug = args.debug

    if args.configfile:
        configfile = args.configfile
    else:
        configfile = "config.env"

    if args.inputfile:
        inputfile = args.inputfile

    if args.title:
        title = args.title

    if args.episode:
        episode = args.episode

    if args.podcasturl:
        podcasturl = args.podcasturl


def main():
    try:
        parseCommandLine()
        bskybot = BlueskyPostBot(configfile)
        if inputfile:
            podcast = PodcastMetadata(inputfile)
            metadata = podcast.extractMetadata()
            postMetadata(bskybot, metadata)
        
        if len(title) <= 0:
            print(f"Missing title")
            raise SystemExit(-1)

        if podcasturl:
            post_title = title
            if episode > 0:
                if title.startswith(f"Episode {episode}:"):
                    post_title = title
                elif title.startswith(f"{episode}:"):
                    post_title = f"Episode {episode}: {title[4:].strip()}"
                else:
                    post_title = f"Episode {episode}: {title}"
            else:
                print(f"Missing episode number")
                raise SystemExit(-1)

            postToBsky(bskybot, post_title, podcasturl)

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()