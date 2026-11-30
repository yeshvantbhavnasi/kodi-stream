# Shared UI constants, state, ListItem builders, and Netflix-style metadata enrichment.
import os
import re
import threading
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

import audit
import catalogue as cat
import db
import meta as meta_lib
import youtube as yt

ADDON = xbmcaddon.Addon('script.stream')
ADDON_PATH = xbmcvfs.translatePath(ADDON.getAddonInfo('path'))

ROWS = 18
ROW_LIMIT = 40  # tiles per row before See all; a TV stick holds rows of forty posters comfortably
TABS_ID = 100
CLOSE_ID = 110
SEARCH_ID = 120
GEAR_ID = 130
PROFILE_ID = 140
TOP_BAR = (TABS_ID, CLOSE_ID, SEARCH_ID, GEAR_ID, PROFILE_ID)
FILTER_ID = 160  # the genre / language / topic strip under the top bar
BACK_ID = 170    # the Back button on inner screens of the touch layout
FIRST_ROW = 200
BROWSE_FIRST = 400  # header 'Browse all ›' buttons on each row (400..417)
PANEL = 50
EPISODE_LIST = 51   # shows episodes as a sleek list instead of poster tiles

ACTION_LEFT, ACTION_RIGHT = 1, 2
ACTION_DOWN = 4
ACTION_BACK = (9, 10, 92)  # parent dir, previous menu, nav back
ACTION_INFO = 11           # the Info key on a remote plays the trailer of the highlighted title
ACTION_DELETE = 80         # the Delete / Clear key takes a part-watched title off Continue Watching
ACTION_CONTEXT = 117

# Touch screens: Kodi turns a tap into a mouse click, a long press into a right click, and swipes into gestures.
ACTION_MOUSE = range(100, 108)
ACTION_RIGHT_CLICK = 101
SWIPE_UP = range(531, 541)
SWIPE_DOWN = range(541, 551)

IDLE_AFTER = 60  # seconds without a key press before the home screen showcases recommended titles

# True while a click callback is being handled so queued remote key-repeats never fire twice.
BUSY = {'on': False}
# The open home screen, so it can refresh Continue Watching when playback finishes.
HOME = {'window': None}
# Set when the viewer chooses "Go to Home" inside a nested screen; every open inner window closes on seeing it.
NAV = {'home': False}
OPEN = {'grids': 0}  # how many inner screens or modal sheets are open above the home screen
CURRENT = {'profile': None}  # the viewer profile in use

# Sports the viewer can follow, and the words that identify each in the catalogue's section names.
SPORTS = {
    'Cricket': ['cricket'],
    'Football (soccer)': ['epl', 'uefa', 'soccer', 'mls', 'fifa', 'bein', 'dazn'],
    'Formula 1 and racing': ['formula', 'race'],
    'Tennis': ['tennis'],
    'Golf': ['golf'],
    'Basketball': ['nba', 'ncaa'],
    'American football': ['nfl', 'ncaa'],
    'Baseball': ['mlb'],
    'Ice hockey': ['nhl', 'hockey', 'ohl'],
}
EVENT_WORDS = ('tour', 'series', ' cup', 'trophy', ' vs ', 'final', 'league', '20')

# Release-quality words that appear in titles. Cinema recordings are called out prominently on posters & pages.
QUALITY = re.compile(
    r'\s*[\[(]?\b(?:HQ\s*|Clean\s*)?'
    r'(Pre[-\s]?DVD(?:Rip)?|DVD[-\s]?Scr(?:eener|Rip)?|HD[-\s]?CAM(?:Rip)?|CAMRip|HQCAM|'
    r'HD[-\s]?TS(?:Rip)?|TSRip|HD[-\s]?TC|Theatre\s*Print|Theater\s*Print|CAM|TS|'
    r'DVDRip|HDRip|WEBRip|WEB[-\s]?DL|Blu[-\s]?Ray|BRRip|4K|UHD)\b[\])]?',
    re.I,
)
PLOT_CINEMA = re.compile(
    r'\b(Pre[-\s]?DVD(?:Rip)?|DVD[-\s]?Scr(?:eener|Rip)?|HD[-\s]?CAM(?:Rip)?|CAMRip|Theatre\s*Print|Theater\s*Print)\b',
    re.I,
)
CINEMA_TAGS = ('predvd', 'dvdscr', 'hdcam', 'hdts', 'hdtc', 'cam', 'ts')
KODI_TAGS = re.compile(r'\[/?(?:B|I|COLOR[^\]]*|UPPERCASE|LOWERCASE|CAPITALIZE|LIGHT)\]', re.I)


def _canonical_tag(raw):
    low = re.sub(r'[-\s]+', '', (raw or '').lower())
    if low.startswith('predvd') or 'theatreprint' in low or 'theaterprint' in low:
        return 'PreDVD'
    if low.startswith('dvdscr'):
        return 'DVDScr'
    if low in ('hdcam', 'hdcamrip', 'camrip', 'hqcam'):
        return 'HDCAM'
    if low in ('hdts', 'hdtsrip', 'tsrip'):
        return 'HDTS'
    if low == 'hdtc':
        return 'HDTC'
    if low in ('cam', 'ts', '4k', 'uhd'):
        return low.upper()
    if low in ('bluray', 'brrip'):
        return 'BluRay'
    if low == 'webdl':
        return 'WEB-DL'
    if low == 'webrip':
        return 'WEBRip'
    if low == 'hdrip':
        return 'HDRip'
    if low == 'dvdrip':
        return 'DVDRip'
    return raw.upper() if len(raw) <= 4 else raw


def is_cinema_tag(tag):
    return (tag or '').lower() in CINEMA_TAGS


def strip_kodi_tags(text):
    return KODI_TAGS.sub('', text or '').strip()


def touch_mode():
    """Phones and tablets get the touch layout. Setting: 0 Auto (iPhone and iPad), 1 On, 2 Off."""
    choice = ADDON.getSetting('touch') or '0'
    if choice != '0':
        return choice == '1'
    return xbmc.getCondVisibility('System.Platform.IOS + !System.Platform.TVOS')


TOUCH = touch_mode()


def skin(name):
    touch_skins = ('home', 'grid', 'title', 'search', 'menu')
    return 'script-stream-{0}{1}.xml'.format(name, '-touch' if TOUCH and name in touch_skins else '')


def touch_words(hint):
    """Translate remote hint wording for touch screens."""
    if not TOUCH:
        return hint
    for word in ('Play', 'Resume', 'Open'):
        hint = hint.replace('OK  ' + word, 'Tap  ' + word)
    return hint.replace('OK  Choose', 'Tap  Choose').replace('Hold OK', 'Press and hold')


def quality_of(name, plot=''):
    """(clean title, canonical tag, note) - tag is the release quality in the title (or cinema print in plot)."""
    found = QUALITY.search(name or '')
    if not found:
        pfound = PLOT_CINEMA.search(plot or '')
        if not pfound:
            return name, '', ''
        tag = _canonical_tag(pfound.group(1))
        return name, tag, 'Cinema recording, lower picture and sound quality'
    tag = _canonical_tag(found.group(1))
    note = 'Cinema recording, lower picture and sound quality' if is_cinema_tag(tag) else tag + ' copy'
    cleaned = re.sub(r'\s*[-–:|]+\s*$', '', QUALITY.sub('', name).strip()).strip()
    return cleaned or name, tag, note


def clock(seconds):
    seconds = max(0, int(seconds))
    h, m, s = seconds // 3600, (seconds % 3600) // 60, seconds % 60
    return '{0}:{1:02d}:{2:02d}'.format(h, m, s) if h else '{0}:{1:02d}'.format(m, s)


def shorten(text, limit=32):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def notify(text, ms=3000):
    xbmcgui.Dialog().notification('Stream', text, xbmcgui.NOTIFICATION_INFO, ms)


def watch_visibility(window):
    """Close a screen of ours that Kodi has put another window on top of (for example after the remote's Home key).
    Otherwise it would stay open unseen, holding memory, and block Stream from being opened again."""
    monitor = xbmc.Monitor()
    away = 0
    while not window.closed and not monitor.waitForAbort(2):
        current = xbmcgui.getCurrentWindowId()
        # Addon windows are numbered from 13000; 12005 and 12006 are full-screen video and music.
        if current >= 13000 or current in (12005, 12006):
            away = 0
            continue
        away += 1
        if away >= 3:
            audit.event('left_behind', kodi_window=current)
            window.close()
            return


def exclusive(handler):
    """Run a window callback only if no other callback of ours is in progress and the window is still open."""
    def wrapped(self, *args):
        if BUSY['on'] or getattr(self, 'closed', False):
            return
        BUSY['on'] = True
        try:
            handler(self, *args)
        except Exception:
            audit.error(handler.__name__)
        finally:
            BUSY['on'] = False
    return wrapped


def format_hero_meta(rating='', year='', length='', genres='', lang='', providers='', tag='', fallback=''):
    """Build a Netflix-style rich metadata line where only the rating/match pops in Netflix Green (#46D369),
    core facts sit in crisp off-white (#E5E5EA), and quality tags carry subtle semantic colour."""
    lead = ''
    if rating:
        lead = '[B][COLOR FF46D369]{0}[/COLOR][/B]'.format(rating)
    core_parts = [p for p in (year, length, genres, lang, providers) if p]
    if not lead and not core_parts and fallback:
        parts = [p.strip() for p in fallback.split(' · ') if p.strip()]
        if parts and (parts[0].startswith(('★', '#', 'Resume', 'Best match', 'Live'))):
            lead_color = 'FFE50914' if parts[0].startswith(('#', 'Live')) else 'FF46D369'
            lead = '[B][COLOR {0}]{1}[/COLOR][/B]'.format(lead_color, parts[0])
            core_parts = parts[1:]
        else:
            core_parts = parts
    core = '[COLOR FFD8D8E0]{0}[/COLOR]'.format('  ·  '.join(core_parts)) if core_parts else ''
    badge = ''
    if tag:
        low = tag.lower()
        if is_cinema_tag(low):
            badge = '[B][COLOR FFF87171]{0}[/COLOR][/B]'.format(tag)
        elif low in ('4k', 'uhd', 'bluray', 'web-dl', 'webrip', 'hdrip'):
            badge = '[B][COLOR FFF5C518]{0}[/COLOR][/B]'.format(tag)
    pieces = [x for x in (lead, core, badge) if x]
    return '   '.join(pieces)


def _eyebrow_for(item, parent, video=False, live=False, series=None, category_folder=False):
    if live:
        return 'LIVE TV'
    if video:
        return 'YOUTUBE'
    if series or (item.get('t') == 'folder' and not category_folder and cat.section_of(parent or '')[0]):
        return 'SERIES'
    if item.get('t') == 'play' and cat.section_of(parent or '')[0]:
        return 'FILM'
    return ''


def list_item(item, parent, group=None, meta=None, saved=False, suggestion=False, label=None, series=None, progress=0):
    video = yt.is_youtube(item.get('url'))
    live = item['t'] == 'play' and cat.is_live(item)
    category_folder = item['t'] == 'folder' and (label == 'See all ›' or cat.is_category(item.get('url', '')))
    # Channel names such as '... 4K' and YouTube titles are not release tags; movies and non-category folders are checked.
    titled = item['t'] in ('play', 'folder') and not live and not video and not category_folder
    clean, tag, note = (
        quality_of(item['name'], item.get('plot', '') if item['t'] == 'play' else '')
        if titled else (yt.clean(item['name']) if video else item['name'], '', '')
    )
    li = xbmcgui.ListItem(label=label or clean)
    li.setProperty('tag', tag)
    if item.get('img') and not cat.GENERIC_IMG.search(item['img']):
        li.setArt({'thumb': item['img']})  # a placeholder image is left out so a real poster can be looked up
    if item.get('backdrop'):
        li.setArt({'fanart': item['backdrop']})
    if item.get('duration'):
        li.setProperty('length', clock(item['duration']))
    if progress:
        li.setProperty('progress', str(min(99, max(1, int(progress)))))
    li.setProperty('name', item['name'])
    li.setProperty('plot', item.get('plot', ''))
    if meta is None:
        meta = (item.get('by') or 'YouTube') if video and item['t'] == 'play' else cat.title_case(group) if group and item['t'] == 'play' else ''
        if video and item.get('when'):
            meta += ' · ' + yt.when_text(item['when'])
    base_meta = meta or ''
    if note:
        meta = (meta + ' · ' if meta else '') + note
    li.setProperty('meta', meta)
    li.setProperty('base_meta', base_meta)
    li.setProperty('eyebrow', _eyebrow_for(item, parent, video=video, live=live, series=series, category_folder=category_folder))
    year_match = re.search(r'\(((?:19|20)\d{2})\)', item.get('name') or '')
    year_str = year_match.group(1) if year_match and titled else ''
    li.setProperty('hero_meta', format_hero_meta(
        year=year_str,
        tag=tag,
        fallback=base_meta or meta,
    ))
    if live:
        li.setProperty('logo', '1')
        li.setProperty('card', '1')  # channels are drawn as square cards rather than posters
    elif video and item['t'] == 'play':
        li.setProperty('wide', '1')  # YouTube thumbnails are 16:9, so videos get a wide tile instead of a poster
    li.setProperty('t', item['t'])
    hint = ('OK  Resume' if progress else 'OK  Play') if item['t'] == 'play' else 'OK  Open'
    if video and item['t'] == 'play':
        hint += '     Hold OK  Subscribe to channel, My List'
    elif (titled or (item['t'] == 'folder' and not category_folder)) and not series and cat.section_of(parent or '')[0]:
        hint += '     Hold OK  My List, Like'   # a movie or show from the catalogue
        li.setProperty('trailer', 'find')  # has a trailer (hold OK or Info); TMDb's own pick replaces this once looked up
    elif not category_folder and item['t'] in ('play', 'folder'):
        hint += '     Hold OK  More options'
    li.setProperty('hint', touch_words(hint))
    li.setProperty('url', item.get('url', ''))
    li.setProperty('i', str(item.get('i', 1)))
    li.setProperty('parent', parent or '')
    li.setProperty('group', group or '')
    li.setProperty('series', series or '')
    if item.get('season'):
        li.setProperty('season', item['season'])  # saved episodes remember their season, for the S/E tag and Up Next
    li.setProperty('saved', '1' if saved else '')
    li.setProperty('suggestion', '1' if suggestion else '')
    return li


def see_all_tile(title, url, group, note='Browse all · pages, years, search'):
    """The 'See all ›' tile at the end of a browseable row."""
    li = list_item({'t': 'folder', 'name': title, 'url': url}, url, group, meta=note, label='See all ›')
    li.setProperty('trailer', '')
    li.setProperty('eyebrow', '')
    return li


def entry_item(entry, **kwargs):
    # A saved label is only needed for episodes ("Show · Episode 5"); other titles use their cleaned name.
    kwargs.setdefault('label', entry.get('label') if entry.get('series') else None)
    kwargs.setdefault('series', entry.get('series'))
    kwargs.setdefault('progress', entry.get('progress', 0))
    li = list_item(entry['item'], entry['parent'], entry.get('group'), saved=True, **kwargs)
    if entry.get('rank'):
        li.setProperty('rank', str(entry['rank']))
        li.setProperty('eyebrow', 'TOP 10  ·  #{0} TODAY'.format(entry['rank']))
    if entry.get('progress'):
        # A part-watched title: the Delete key, or hold OK, takes it off Continue Watching.
        li.setProperty('removable', '1')
        li.setProperty(
            'hint',
            li.getProperty('hint').replace('Hold OK  ', 'Hold OK  Remove, ').replace('Press and hold  ', 'Press and hold  Remove, '),
        )
    return li


def episode_tag(item):
    """'S2 · E5' for an episode, from its season folder ("Season 2") or its name ("Episode 5. Show S02 1080",
    "S02E05", "Ep 5"). Whichever part cannot be found is left out; '' when neither is known."""
    name = item.get('name') or ''
    season = re.search(r'(\d+)', item.get('season') or '') or re.search(r'\bS(?:eason)?\s*0*(\d{1,2})(?=\b|E\d)', name, re.I)
    episode = (re.search(r'\bS\d{1,2}\s*E0*(\d{1,3})\b', name, re.I)
               or re.search(r'\b(?:Episode|Ep|E)\.?\s*0*(\d{1,3})\b', name, re.I)
               or re.match(r'\s*0*(\d{1,3})\b', name))
    parts = ['S' + str(int(season.group(1)))] if season else []
    if episode:
        parts.append('E' + str(int(episode.group(1))))
    return ' · '.join(parts)


def watched_item(entry):
    """A tile for Continue Watching and Recently Played. An episode is shown as its show (one tile per show, see
    db.recent(fold=True)), tagged with the season and episode it is on; OK carries on with that episode."""
    series = entry.get('series')
    if not series:
        return entry_item(entry)
    tag = episode_tag(entry['item'])
    note = 'Resume ' + tag if entry.get('progress') else tag
    li = entry_item(entry, label=quality_of(series)[0] or series, meta=note or cat.title_case(entry.get('group') or ''))
    li.setProperty('folded', '1')
    li.setProperty('eyebrow', 'CONTINUE WATCHING' if entry.get('progress') else 'SERIES')
    return li


def remove_from_continue_watching(li):
    """Clear a highlighted part-watched title's position. True when something was removed."""
    if not li or not li.getProperty('removable'):
        return False
    db.clear_progress(db.play_key(item_of(li)))
    notify('Removed from Continue Watching', 2500)
    return True


def tile(label, kind, **props):
    li = xbmcgui.ListItem(label=label)
    li.setProperty('t', kind)
    li.setProperty('card', '1')
    li.setProperty('hint', touch_words('OK  Choose'))
    for key, value in props.items():
        li.setProperty(key, value)
    if props.get('meta'):
        li.setProperty('hero_meta', format_hero_meta(fallback=props['meta']))
    return li


def item_of(li):
    item = {'t': li.getProperty('t'), 'name': li.getProperty('name') or li.getLabel(), 'url': li.getProperty('url'),
            'i': int(li.getProperty('i') or 1)}
    if li.getArt('thumb'):
        item['img'] = li.getArt('thumb')
    if li.getProperty('plot'):
        item['plot'] = li.getProperty('plot')
    return item


def is_title(li):
    """True for movies and shows from the catalogue (not channels, episodes, tiles or 'See all')."""
    return (li.getProperty('t') in ('play', 'folder') and not li.getProperty('logo') and not li.getProperty('series')
            and not li.getProperty('show') and li.getLabel() != 'See all ›' and bool(cat.section_of(li.getProperty('parent'))[0])
            and not (li.getProperty('t') == 'folder' and cat.is_category(li.getProperty('url'))))


def apply_details(li, data):
    """Put a looked-up rating, structured Netflix hero facts, and TMDb artwork/overview onto a tile."""
    if not data:
        return
    rating = meta_lib.rating_text(data)
    genres = ', '.join(data.get('genres', [])[:2])
    length = meta_lib.length_text(data)
    if not li.getProperty('tagged'):
        # Rating, length and genres lead the description line: "★ 7.4 · 2h 13m · Action, Thriller · Telugu".
        li.setProperty('tagged', '1')
        li.setProperty('rating', rating)
        li.setProperty('genres', genres)
        base_meta = li.getProperty('base_meta') or li.getProperty('meta')
        line = ' · '.join(x for x in (rating, length, genres, li.getProperty('meta')) if x)
        li.setProperty('meta', line)
        rank = li.getProperty('rank')
        if rank:
            li.setProperty('eyebrow', 'TOP 10  ·  #{0} TODAY'.format(rank))
        elif not li.getProperty('eyebrow'):
            li.setProperty('eyebrow', 'SERIES' if data.get('kind') == 'tv' else 'FILM')
        lang_label = cat.title_case(li.getProperty('group') or '')
        extra_note = base_meta if (base_meta and base_meta.lower() != lang_label.lower()) else lang_label
        li.setProperty('hero_meta', format_hero_meta(
            rating=rating,
            year=data.get('year') or '',
            length=length,
            genres=genres,
            lang=extra_note,
            tag=li.getProperty('tag') or '',
            fallback=line,
        ))
    if not li.getArt('thumb') and data.get('poster'):
        li.setArt({'thumb': data['poster']})
    if data.get('backdrop') and not li.getArt('fanart'):
        li.setArt({'fanart': data['backdrop']})  # the billboard behind the highlighted title
    plot = li.getProperty('plot')
    # The catalogue's descriptions often arrive with their punctuation stripped; TMDb's reads better.
    if data.get('overview') and (not plot or '.' not in plot):
        li.setProperty('plot', data['overview'])
    people = meta_lib.people_text(data)
    if people:
        li.setProperty('cast', people)
    if data.get('trailer'):
        li.setProperty('trailer', data['trailer'])


def enrich(control, still_wanted, limit, lock, start=0):
    """Look up ratings for up to `limit` tiles of a row or grid starting at `start`, one at a time, while that screen
    is still showing. The lookup itself runs unlocked; reading and changing a tile happens under the screen's lock."""
    if not meta_lib.enabled():
        return
    try:
        for n in range(start, start + limit):
            if cat.PLAY_IN_FLIGHT.is_set():
                return
            with lock:
                if not still_wanted() or n >= control.size():
                    return
                li = control.getListItem(n)
                wanted = is_title(li) and not li.getProperty('tagged')
                name, show = li.getProperty('name'), li.getProperty('t') == 'folder'
                lang = li.getProperty('group')
            if not wanted:
                continue
            data = meta_lib.lookup(name, show, lang=lang)
            with lock:
                if not still_wanted() or n >= control.size():
                    return
                li = control.getListItem(n)
                if li.getProperty('name') == name:
                    apply_details(li, data)
    except Exception as e:
        cat.log('enrich stopped: {0}'.format(e))
