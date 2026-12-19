#!/usr/bin/env python3
"""Check Grav front matter and local Markdown/HTML link targets offline."""

import argparse
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
import posixpath
import re
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
import yaml


class Markup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.anchors = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        for attribute in ('id', 'name'):
            if attrs.get(attribute) and (attribute == 'id' or tag == 'a'):
                self.anchors.add(attrs[attribute])
        if tag == 'a' and attrs.get('href'):
            self.links.append((attrs['href'], False))
        if tag in ('img', 'source', 'audio', 'video') and attrs.get('src'):
            self.links.append((attrs['src'], True))


@dataclass
class Page:
    path: Path
    header: dict
    markup: Markup


def load_page(path, markdown):
    lines = path.read_text(encoding='utf-8-sig').splitlines()
    if not lines or lines[0] != '---':
        raise ValueError('missing opening YAML delimiter')
    try:
        end = lines.index('---', 1)
    except ValueError:
        raise ValueError('missing closing YAML delimiter') from None
    header = yaml.safe_load('\n'.join(lines[1:end]))
    if not isinstance(header, dict):
        raise ValueError('YAML front matter must be a mapping')
    for key in ('published', 'visible', 'routable'):
        if key in header and not isinstance(header[key], bool):
            raise ValueError(f'{key} must be a boolean')
    for key in ('taxonomy', 'process', 'markdown', 'routes'):
        if key in header and not isinstance(header[key], dict):
            raise ValueError(f'{key} must be a mapping')
    markup = Markup()
    markup.feed(markdown.render('\n'.join(lines[end + 1:])))
    return Page(path, header, markup)


def route_parts(path):
    return tuple(re.sub(r'^\d+\.', '', part).lower() for part in path.parts)


def normalized(path):
    return posixpath.normpath('/' + str(path).lstrip('/'))


def check(root):
    markdown = MarkdownIt('commonmark', {'html': True}).enable('table')
    pages = []
    errors = 0
    warnings = 0
    local_links = 0
    external = set()
    routes = {}
    files = {}

    def report(kind, path, message):
        nonlocal errors, warnings
        print(f'{kind}: {path.relative_to(root)}: {message}')
        if kind == 'ERROR':
            errors += 1
        elif kind == 'GRAV':
            warnings += 1

    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        files[normalized(relative)] = path
        files[normalized(PurePosixPath(*route_parts(relative.parent), relative.name))] = path
        if path.suffix.lower() != '.md':
            continue
        try:
            page = load_page(path, markdown)
        except (ValueError, OSError, yaml.YAMLError) as exc:
            report('ERROR', path, str(exc))
            continue
        pages.append(page)
        route = PurePosixPath(*route_parts(relative.parent))
        if isinstance(page.header.get('slug'), str):
            route = route.parent / page.header['slug']
        routes[normalized(route)] = page
        routes[normalized(relative.parent)] = page
        page_routes = page.header.get('routes', {})
        if isinstance(page_routes, dict):
            aliases = page_routes.get('aliases', [])
            if isinstance(aliases, str):
                aliases = [aliases]
            if not isinstance(aliases, list):
                report('ERROR', path, 'routes.aliases must be a string or list')
                aliases = []
            for alias in [page_routes.get('default'), page_routes.get('canonical'), *aliases]:
                if isinstance(alias, str):
                    routes[normalized(alias)] = page

    for page in pages:
        relative = page.path.relative_to(root)
        base = PurePosixPath(*route_parts(relative.parent))
        for destination, media in page.markup.links:
            try:
                url = urlsplit(destination)
            except ValueError as exc:
                report('ERROR', page.path, f'{destination}: {exc}')
                continue
            if url.scheme or url.netloc:
                external.add(destination)
                continue
            target = unquote(url.path)
            fragment = unquote(url.fragment)
            if not target:
                if fragment:
                    local_links += 1
                    if fragment in page.markup.anchors:
                        report('OK', page.path, f'explicit anchor #{fragment}')
                    else:
                        report('GRAV', page.path, f'anchor #{fragment}: verify generated HTML')
                continue

            local_links += 1
            if target.startswith('/'):
                candidates = [normalized(target)]
            else:
                candidates = [normalized(relative.parent / target), normalized(base / target)]
            if any(candidate in files for candidate in candidates):
                report('OK', page.path, f'local file {destination}')
                if fragment:
                    report('GRAV', page.path, f'file fragment {destination}: verify rendered target')
                continue
            # Grav can interpret relative links against the page or its parent.
            if not target.startswith('/'):
                candidates.append(normalized(base.parent / target))
            resolved = next((routes[candidate] for candidate in candidates if candidate in routes), None)
            if resolved and not media:
                detail = f'page exists: {resolved.path.relative_to(root)}'
                if resolved.header.get('published') is False:
                    detail += '; unpublished'
                if fragment and fragment not in resolved.markup.anchors:
                    detail += '; generated anchor unverified'
                report('GRAV', page.path, f'{destination}: {detail}')
                continue
            suffix = PurePosixPath(target).suffix.lower()
            if media or suffix not in ('', '.html', '.htm', '.rss', '.atom', '.json', '.xml'):
                # Root paths can also refer to resources outside user/pages.
                if target.startswith('/') and not any(
                    target.startswith(route.rstrip('/') + '/') for route in routes
                ):
                    report('GRAV', page.path, f'{destination}: resource outside known pages')
                else:
                    report('ERROR', page.path, f'missing local file {destination}')
            else:
                report('GRAV', page.path, f'{destination}: route not resolved statically')

    if not pages and not errors:
        print('ERROR: no Markdown pages found')
        errors += 1
    print(f'Pages: {len(pages)}, local link targets: {local_links}, '
          f'external URLs: {len(external)}, Grav checks: {warnings}, errors: {errors}')
    return bool(errors)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pages', type=Path, default=Path(__file__).resolve().parents[1] / 'pages')
    args = parser.parse_args()
    if not args.pages.is_dir():
        parser.error(f'pages directory does not exist: {args.pages}')
    raise SystemExit(check(args.pages.resolve()))
