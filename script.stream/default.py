# Stream home screen & session entrypoint.
# Playback, modals, setup, search, grids, and title pages live in resources/lib/.
import os
import re
import sys
import threading
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

ADDON = xbmcaddon.Addon('script.stream')
ADDON_PATH = xbmcvfs.translatePath(ADDON.getAddonInfo('path'))
sys.path.insert(0, os.path.join(ADDON_PATH, 'resources', 'lib'))

import ai  # noqa: E402
import audit  # noqa: E402
import catalogue as cat  # noqa: E402
import common  # noqa: E402
import db  # noqa: E402
import dialogs  # noqa: E402
import discover  # noqa: E402
import downloads as dl  # noqa: E402
import grid_page  # noqa: E402
import library  # noqa: E402
import meta as meta_lib  # noqa: E402
import player  # noqa: E402
import recs  # noqa: E402
import report  # noqa: E402
import search_dialog  # noqa: E402
import setup_flow  # noqa: E402
import title_page  # noqa: E402
import youtube as yt  # noqa: E402

ROWS = common.ROWS
ROW_LIMIT = common.ROW_LIMIT
TABS_ID = common.TABS_ID
CLOSE_ID = common.CLOSE_ID
SEARCH_ID = common.SEARCH_ID
GEAR_ID = common.GEAR_ID
PROFILE_ID = common.PROFILE_ID
TOP_BAR = common.TOP_BAR
FILTER_ID = common.FILTER_ID
FIRST_ROW = common.FIRST_ROW
BROWSE_FIRST = common.BROWSE_FIRST

TABS = [
    ('home', 'Home'),
    ('movies', 'Movies'),
    ('shows', 'Shows'),
    ('youtube', 'YouTube'),
    ('live', 'Live TV'),
    ('sports', 'Sports'),
    ('mylist', 'My Stuff'),
]
KIDS_TABS = [
    ('home', 'Home'),
    ('kids', 'Movies and Shows'),
    ('live', 'Kids TV'),
    ('mylist', 'My Stuff'),
]


class Home(xbmcgui.WindowXML):
    def onInit(self):
        if getattr(self, 'ready', False):
            return
        self.ready = True
        audit.event('window_init')
        self.token = 0
        self.touched = False
        self.switch = False
        self.closed = False
        self.workers = []
        self.tab = 'home'
        self.ui_lock = threading.Lock()   # held for every change to the row controls
        self.pending = ('home', 0)
        self.settling = False
        self.filter = None        # genre chosen on the Movies or Shows strip
        self.year_filter = None   # release year chosen via By Year on Movies or Shows
        self.letter_filter = None  # A-Z letter chosen via A-Z on Movies or Shows
        self.search_query = None  # active grouped search query on Movies, Shows, or global search view
        self.live_langs = []      # cached Live TV language folders for the top filter strip
        self.active_live_lang = ''
        self.row_browse = {}      # slot -> ('dir', title, url, group) or ('entries', title, group, entries)
        self.more_entries = {}    # row title -> (group, full entries list)
        self.strip_for = None     # stamp the strip chips were built for
        self.armed = None
        common.HOME['window'] = self
        self.setProperty('kids', '1' if db.KIDS else '')
        tabs = []
        names = list(KIDS_TABS if db.KIDS else TABS)
        if not db.KIDS and not yt.installed():
            names = [t for t in names if t[0] != 'youtube']
        if common.TOUCH:
            names = [t for t in names if t[0] not in ('mylist', 'history')] + [('downloads', 'Downloads')]
        for key, label in names:
            li = xbmcgui.ListItem(label=label)
            li.setProperty('key', key)
            tabs.append(li)
        self.getControl(TABS_ID).addItems(tabs)
        if common.TOUCH and any(e.get('state') == 'done' for e in dl.all_entries()) and not setup_flow.online():
            self.getControl(TABS_ID).selectItem([n for n, _ in names].index('downloads'))
            self.load_tab('downloads')
            common.notify('No connection. Showing your downloads.', 4000)
        else:
            self.load_tab('home')
        if common.TOUCH:
            self.spawn(self.download_progress)
        self.spawn(self.background)
        self.spawn(self.keeper)
        library.start(lambda: common.BUSY['on'] or self.closed or player.PLAYER.isPlaying())
        self.spawn(self.billboard)
        self.spawn(common.watch_visibility, self)

    def keeper(self):
        """While Stream is open: hourly catalogue/metadata/video refresh, plus background recs checks."""
        monitor = xbmc.Monitor()
        last_hourly = time.time()
        while not self.closed and not monitor.waitForAbort(60):
            if common.BUSY['on'] or player.PLAYER.isPlaying() or cat.PLAY_IN_FLIGHT.is_set():
                continue
            try:
                now = time.time()
                if now - last_hourly >= ai.REFRESH_AFTER:
                    last_hourly = now
                    cat.warm_index(ai.REFRESH_AFTER)
                    meta_lib.warm(120)
                    gathered = recs.refresh_videos(ai.REFRESH_AFTER)
                    if recs.resolve_lists() or gathered:
                        recs.mark_dirty()
                    recs.share_catalogue()
                made = ai.recommend(cat.top_groups(), pool=recs.pool_for_model())
                if made:
                    recs.mark_dirty()
                    common.notify('Recommendations updated' + ai.engine_note().replace('  \u00b7  ', ' \u00b7 '), 4000)
                if not recs.stale():
                    continue
                recs.rows(force=True)
                idle = (
                    xbmc.getGlobalIdleTime() >= common.IDLE_AFTER
                    and not common.OPEN['grids']
                    and xbmcgui.getCurrentWindowDialogId() == 9999
                )
                if self.tab == 'home' and idle and not self.closed:
                    self.load_tab('home')
            except Exception as e:
                cat.log('hourly refresh failed: {0}'.format(e))

    def background(self):
        """Keep the local index and suggestions fresh without holding up the screen."""
        try:
            cat.warm_index()
            meta_lib.warm(40)
            gathered = recs.refresh_videos()
            gathered = recs.resolve_lists() or gathered
            recs.share_catalogue()
            if ai.recommend(cat.top_groups(), pool=recs.pool_for_model()) or gathered:
                recs.rows(force=True)
                if not self.touched and not self.closed and self.tab == 'home':
                    self.load_tab('home')
        except Exception as e:
            cat.log('background refresh failed: {0}'.format(e))
            audit.error('home.background')

    def spawn(self, target, *args):
        self.workers = [t for t in getattr(self, 'workers', []) if t.is_alive()]
        thread = threading.Thread(target=target, args=args, daemon=True)
        self.workers.append(thread)
        thread.start()

    def finish(self):
        self.closed = True
        library.stop()
        for thread in getattr(self, 'workers', []):
            thread.join(4)

    def close(self):
        if not getattr(self, 'closed', False):
            self.closed = True
            xbmcgui.WindowXML.close(self)

    def go_home(self, focus=True):
        common.NAV['home'] = False
        self.getControl(TABS_ID).selectItem(0)
        self.load_tab('home', focus)

    def grouped_rows(self, heading, entries):
        """Entries grouped into one row per language (Telugu first, Hindi secondary), with Browse all & See all ›."""
        rows, by_lang = [], {}
        self.more_entries = {}
        for e in entries:
            by_lang.setdefault(cat.title_case(e.get('group') or 'Other'), []).append(e)
        order = cat.top_groups()
        for lang in sorted(by_lang, key=lambda l: db.language_rank(l, order)):
            found = by_lang[lang]
            title = '{0} · {1}'.format(heading, lang)
            meta_entries = [dict(e, meta=e.get('meta') or lang) for e in found]
            tiles = [common.entry_item(e, meta=e.get('meta') or lang) for e in found[:ROW_LIMIT]]
            if len(found) > 8:
                self.more_entries[title] = (lang, meta_entries)
            if len(found) > ROW_LIMIT:
                more = common.list_item(
                    {'t': 'more', 'name': title, 'url': ''}, '', lang,
                    meta='See all {0} titles'.format(len(found)), label='See all ›',
                )
                more.setProperty('trailer', '')
                more.setProperty('more_key', title)
                tiles.append(more)
            rows.append(('items', title, tiles))
        return rows

    def grouped_search_rows(self, query, kinds=None):
        """Search results grouped into rows by section/group (Telugu first, Hindi secondary), plus matching TV channels."""
        started = time.time()
        self.more_entries = {}
        rows = []
        order = cat.top_groups()
        kind_order = {'Movies': 0, 'Web Series': 1, 'TV Shows': 2, 'English TV': 3, 'Kids': 4}
        q = (query or '').strip()
        if not q:
            return rows

        groups = [] if db.KIDS else library.matching_groups(q, kinds=kinds)
        if groups:
            gtitle = 'Groups & Channels · “{0}”'.format(q)
            gtiles = [common.entry_item(g, meta=g.get('meta')) for g in groups[:ROW_LIMIT]]
            if len(groups) > 8:
                self.more_entries[gtitle] = ('', groups)
            rows.append(('items', gtitle, gtiles))

        saved = [] if db.KIDS else library.search(q, kinds=kinds, limit=200)
        local = [dict(hit, meta=cat.title_case(hit.get('group') or '')) for hit in db.find_names(q, 50)
                 if not kinds or not hit.get('kind') or hit.get('kind') in kinds]
        local = db.only_chosen(local, lambda e: e.get('group')) if local else []
        entries = list(saved)
        seen_names = {(e['item']['name'].lower(), (e.get('group') or '').lower()) for e in entries}
        for e in local:
            key = (e['item']['name'].lower(), (e.get('group') or '').lower())
            if key not in seen_names:
                seen_names.add(key)
                entries.append(e)
        if not entries and not groups:
            live = cat.rank_results(q, cat.search(q))
            if kinds:
                allowed = set(kinds)
                live = [
                    e for e in live
                    if cat.section_of(e.get('parent') or '')[0] in allowed or not cat.section_of(e.get('parent') or '')[0]
                ]
            for e in live:
                key = (e['item']['name'].lower(), (e.get('group') or '').lower())
                if key not in seen_names:
                    seen_names.add(key)
                    entries.append(e)

        if kinds is None and len(q.split()) >= 3:
            smart, ai_seen = [], set()
            try:
                for pick in ai.smart_search(q):
                    name = pick['entry']['item']['name']
                    if name not in ai_seen:
                        ai_seen.add(name)
                        smart.append(dict(pick['entry'], meta='Best match · ' + (pick['reason'] or 'chosen by AI')))
            except Exception:
                smart = []
            if smart:
                stitle = 'Best Matches · “{0}”'.format(q)
                rows.append(('items', stitle, [common.entry_item(e, meta=e.get('meta')) for e in smart[:ROW_LIMIT]]))
                if len(smart) > 8:
                    self.more_entries[stitle] = ('', smart)

        buckets = {}
        for e in entries:
            lang = cat.title_case(e.get('group') or 'Other')
            kind = (
                e.get('kind')
                or cat.section_of(e.get('parent') or '')[0]
                or ('Shows' if kinds == discover.SHOW_KINDS else 'Movies' if kinds == discover.MOVIE_KINDS else 'Titles')
            )
            buckets.setdefault((lang, kind), []).append(e)
        for (lang, kind) in sorted(buckets, key=lambda lk: (db.language_rank(lk[0], order), kind_order.get(lk[1], 9), lk[1])):
            found = buckets[(lang, kind)]
            if kind == 'English TV':
                label_group = 'English TV Shows'
            elif lang.lower() in kind.lower():
                label_group = kind
            else:
                label_group = '{0} {1}'.format(lang, kind)
            title = '“{0}” · {1}'.format(q, label_group)
            tiles = [common.entry_item(e, meta=e.get('meta') or label_group) for e in found[:ROW_LIMIT]]
            if len(found) > 8:
                self.more_entries[title] = (lang, [dict(e, meta=e.get('meta') or label_group) for e in found])
            if len(found) > ROW_LIMIT:
                more = common.list_item(
                    {'t': 'more', 'name': title, 'url': ''}, '', lang,
                    meta='See all {0} titles'.format(len(found)), label='See all ›',
                )
                more.setProperty('trailer', '')
                more.setProperty('more_key', title)
                tiles.append(more)
            rows.append(('items', title, tiles))

        if kinds is None:
            have = {e['item']['name'] for e in entries}
            related = []
            for word in [w for w in re.findall(r'\w+', q) if len(w) > 3][:4]:
                for hit in db.only_chosen(db.find_titles(word, 30), lambda e: e.get('group')):
                    if hit['item']['name'] not in have:
                        have.add(hit['item']['name'])
                        related.append(dict(hit, meta='Related · ' + cat.title_case(hit.get('group') or '')))
            if related:
                rtitle = 'Related · “{0}”'.format(q)
                rows.append(('items', rtitle, [common.entry_item(e, meta=e.get('meta')) for e in related[:ROW_LIMIT]]))
                if len(related) > 8:
                    self.more_entries[rtitle] = ('', related)

        more_search = [cat.search_tile(q, base) for base in cat.search_sources(chosen_only=True, kinds=kinds)]
        if kinds is None and yt.installed():
            more_search.append(yt.search_entry(q))
        if more_search:
            mtitle = 'More Search · Sasta TV' + (' & YouTube' if kinds is None and yt.installed() else '')
            rows.append(('items', mtitle, [common.entry_item(e, meta=e.get('meta')) for e in more_search[:ROW_LIMIT]]))

        audit.event('search', tab=self.tab, query=q[:80], local_hits=len(saved), group_hits=len(groups),
                    rows=len(rows), ms=int((time.time() - started) * 1000))
        return rows

    def filtered_rows(self, kinds):
        entries = discover.genre_entries(self.filter, kinds, 400)
        return self.grouped_rows(self.filter, entries)

    def show_filters(self, key):
        """Fill the horizontal filter strip on Movies, Shows, Search, and Live TV; hide it elsewhere."""
        strip = self.getControl(FILTER_ID)
        if key == 'live' and not db.KIDS and self.live_langs:
            self.setProperty('filter', self.active_live_lang)
            stamp = ('live', tuple(l['name'] for l in self.live_langs))
            if self.strip_for == stamp:
                return
            strip.reset()
            chips = [
                common.tile(cat.title_case(lang['name']), 'filter', genre=lang['name'])
                for lang in self.live_langs
            ]
            strip.addItems(chips)
            sel = next((i for i, l in enumerate(self.live_langs) if l['name'] == self.active_live_lang), 0)
            strip.selectItem(sel)
            self.strip_for = stamp
            self.setProperty('filters', '1')
            return

        active = ('__find__' if self.search_query else '__year__' if self.year_filter
                  else '__az__' if self.letter_filter else (self.filter or ''))
        self.setProperty('filter', active)
        if key not in ('movies', 'shows', 'search') or db.KIDS:
            strip.reset()
            self.strip_for = None
            self.setProperty('filters', '')
            return
        stamp = (key, self.year_filter, self.letter_filter, self.search_query)
        if self.strip_for == stamp:
            return
        pos = strip.getSelectedPosition() if self.strip_for and self.strip_for[0] == key else 0
        strip.reset()
        if key == 'search':
            chips = [
                common.tile('← Back Home', 'filter', genre='__home__'),
                common.tile('New Search', 'filter', genre='__find__'),
                common.tile('Browse Movies', 'filter', genre='__browse_movies__'),
                common.tile('Browse Show Groups', 'filter', genre='__browse_shows__'),
            ]
        else:
            kinds = discover.MOVIE_KINDS if key == 'movies' else discover.SHOW_KINDS
            browse_label = 'Browse Sections' if key == 'movies' else 'Browse Groups'
            year_label = 'Year: ' + self.year_filter if self.year_filter else 'By Year'
            az_label = ('A–Z: ' + self.letter_filter if self.letter_filter != 'ALL' else 'A–Z: All') if self.letter_filter else 'A–Z'
            find_label = 'Search: ' + common.shorten(self.search_query, 10) if self.search_query else 'Find Title'
            chips = [
                common.tile('All', 'filter', genre=''),
                common.tile(browse_label, 'filter', genre='__browse__'),
                common.tile(year_label, 'filter', genre='__year__'),
                common.tile(az_label, 'filter', genre='__az__'),
                common.tile(find_label, 'filter', genre='__find__'),
            ]
            for genre, _ in discover.genre_tiles(kinds):
                chips.append(common.tile(genre.replace(' & Mythology', ''), 'filter', genre=genre))
        strip.addItems(chips)
        if 0 <= pos < len(chips):
            strip.selectItem(pos)
        self.strip_for = stamp
        self.setProperty('filters', '1')

    def order_language_rows(self, rows):
        order = cat.top_groups()
        return [r for _, r in sorted(enumerate(rows), key=lambda p: (db.language_rank(p[1][3], order), p[0]))]

    def language_rows(self, root, title, limit):
        folders = [f for f in cat.get_dir(root) if f['t'] == 'folder']
        folders = cat.by_affinity(db.only_chosen(folders, lambda f: f['name']))
        return [('dir', title.format(cat.title_case(f['name'])), f['url'], f['name'], None) for f in folders[:limit]]

    def sports_rows(self, limit):
        root = cat.URLS['sports']
        items = cat.get_dir(root)
        rows = []
        events = [i for i in items if i['t'] == 'play']
        folders = [i for i in items if i['t'] == 'folder']
        known = [w for words in common.SPORTS.values() for w in words]
        event_folders = [
            f for f in folders
            if not any(w in f['name'].lower() for w in known)
            and any(w in f['name'].lower() for w in common.EVENT_WORDS)
        ]
        if events or event_folders:
            rows.append(('items', 'Live Events', [common.list_item(i, root, 'Sports') for i in events + event_folders]))
        sections = [f for f in folders if f not in event_folders]
        kept = [f for f in sections if setup_flow.sport_match(f['name'])] or sections
        rows += [('dir', cat.title_case(f['name']), f['url'], 'Sports', None) for f in kept[:limit]]
        return rows

    def settings_tiles(self):
        tiles = []
        if common.TOUCH:
            tiles = [
                common.tile('My List', 'setting', action='open_mylist', meta='{0} titles'.format(len(db.mylist())),
                            plot='Titles you saved with Add to My List. Press and hold any title to add it.'),
                common.tile('History', 'setting', action='open_history', meta='{0} played'.format(db.history_count()),
                            plot='Everything played on this profile, newest first, with unfinished titles at the top.'),
            ]
        return tiles + self.option_tiles()

    def option_tiles(self):
        last = db.meta('recs', {})
        engine = ai.engine_name(last.get('source')) or ('your languages and likes' if last.get('source') == 'local' else 'not run yet')
        profile = db.meta('profile') or {}
        chosen = ', '.join(profile.get('languages', [])) or 'all languages'
        return [
            common.tile('Tastes', 'setting', action='profile', meta='Now: ' + chosen,
                        plot='Change the languages, genres and sports you chose at setup, and pick more titles you like.'),
            common.tile('Ratings', 'setting', action='ratings',
                        plot='See everything you have marked with Like or Not for me. Hold OK on any title to rate it.'),
            common.tile('Options', 'setting', action='keys',
                        plot='Choose whether Stream opens when Kodi starts and whether problem reports are sent, and enter keys for AI recommendations and ratings.'),
            common.tile('YouTube', 'setting', action='youtube',
                        meta='Add-on ' + ('installed' if yt.installed() else 'not installed'),
                        plot='Sign in to YouTube and add your own Google API key (pasted from a phone or computer).'),
            common.tile('Refresh', 'setting', action='refresh', meta='Last built with: ' + engine,
                        plot='Rebuild the Top Picks and the other recommendation rows now.'),
            common.tile('Library', 'setting', action='library', meta=self.library_note(),
                        plot='Local copy of titles in your languages for instant search and list matching.'),
            common.tile('Reset', 'setting', action='clear_recs', plot='Remove the saved recommendations.'),
            common.tile('Forget', 'setting', action='clear_history',
                        plot='Forget everything played, including resume points and watched episodes.'),
            common.tile('Log', 'setting', action='log',
                        plot='What Stream did recently, including errors and whether the last session ended unexpectedly.'),
            common.tile('Report', 'setting', action='send_log',
                        plot='Email the latest activity log so a problem can be investigated.'),
            common.tile('Profiles', 'setting', action='switch', meta='Now: ' + (common.CURRENT['profile'] or {}).get('name', ''),
                        plot='Switch viewer profile or create a new one. Each profile has its own history, My List, likes and recommendations.'),
            common.tile('Erase', 'setting', action='reset', meta='Erases every profile',
                        plot='Delete all profiles and cached data, then run first-time setup again. API keys entered under Options are kept.'),
            common.tile('PIN', 'setting', action='pin',
                        meta='Locked' if any(p.get('kids') and p.get('pin') for p in db.list_profiles()) else 'No PIN set',
                        plot='Set or change the PIN required to leave a kids profile.'),
        ]

    def download_rows(self):
        entries = dl.all_entries()
        if db.KIDS:
            entries = [e for e in entries if cat.section_of(e['parent'])[0] == 'Kids' or (e.get('group') or '').lower() == 'kids']
        going = [player.download_tile(e) for e in entries if e.get('state') != 'done']
        saved = [player.download_tile(e) for e in entries if e.get('state') == 'done']
        return ([('items', 'Downloading', going)] if going else []) + ([('items', 'Downloaded', saved)] if saved else [])

    def download_progress(self):
        monitor = xbmc.Monitor()
        while not self.closed and not monitor.waitForAbort(2):
            if self.tab != 'downloads' or common.BUSY['on']:
                continue
            finished = False
            with self.ui_lock:
                if self.closed or self.tab != 'downloads':
                    continue
                for n in range(ROWS):
                    if self.getProperty('row{0}.title'.format(n)) != 'Downloading':
                        continue
                    control = self.getControl(FIRST_ROW + n)
                    for i in range(control.size()):
                        li = control.getListItem(i)
                        entry = dl.load(li.getProperty('did'))
                        if entry is None or entry.get('state') == 'done':
                            finished = True
                            continue
                        li.setProperty('meta', dl.status(entry))
                        li.setProperty('progress', str(min(99, max(1, dl.percent(entry)))) if dl.percent(entry) else '')
            if finished and not self.closed:
                self.load_tab('downloads', focus=False)

    def kids_live_rows(self):
        root = [f for f in cat.get_dir(cat.URLS['live']) if f['t'] == 'folder' and f['name'].lower() == 'kids']
        if not root:
            return []
        folders = [f for f in cat.get_dir(root[0]['url']) if f['t'] == 'folder']
        return [('dir', cat.title_case(f['name']) + ' Channels', f['url'], 'Kids', None) for f in folders[:ROWS - 2]]

    def kids_specs(self, key):
        titles = ('dir', 'Movies and Shows', cat.URLS['kids'], 'Kids', None)
        if key == 'home':
            rows = []
            for title, entries in (('Continue Watching', db.continue_watching(fold=True)), ('Recently Played', db.recent(30, fold=True))):
                if entries:
                    rows.append(('items', title, [common.watched_item(e) for e in entries]))
            picks = db.suggestions()
            if picks:
                rows.insert(
                    1 if rows else 0,
                    ('items', 'Recommended for You' + ai.engine_note(),
                     [common.entry_item(p, meta=p['reason'], suggestion=True) for p in picks]),
                )
            learning = [('dir', title, yt.uploads_url(channel_id), 'YouTube', None) for title, channel_id in yt.PINNED]
            learning += [('dir', title, yt.search_url(query), 'YouTube', None) for title, query in yt.TODDLER_ROWS]
            return rows + learning + [titles] + self.kids_live_rows()
        if key == 'kids':
            return [titles]
        if key == 'live':
            return self.kids_live_rows()
        if key == 'mylist':
            saved = db.mylist()
            rows = [('items', 'My List', [common.entry_item(e) for e in saved])] if saved else []
            return rows + self.history_rows()
        if key == 'settings':
            return [('items', 'Settings', [common.tile('Switch profile', 'setting', action='switch',
                                                       meta='Now: ' + (common.CURRENT['profile'] or {}).get('name', ''),
                                                       plot='Choose who is watching.')])]
        return []

    def history_rows(self):
        rows = []
        unfinished = db.continue_watching(40)
        if unfinished:
            rows.append(('items', 'Continue Watching', [common.entry_item(e, meta=e.get('note')) for e in unfinished]))
        played = db.recent(120)
        for title, entries in (('Watched', [e for e in played if not cat.is_live(e['item'])]),
                               ('Channels Watched', [e for e in played if cat.is_live(e['item'])])):
            if entries:
                rows.append(('items', title, [common.entry_item(e, meta=e.get('note')) for e in entries[:60]]))
        return rows

    def youtube_rows(self):
        rows = [('dir', title, yt.uploads_url(channel_id), 'YouTube', None) for title, channel_id in yt.PINNED]
        followed = db.channels()
        if followed:
            rows.append(('dir', 'New from Your Subscriptions', yt.subs_url(), 'YouTube', None))
        for video, name in db.recent_videos(2):
            rows.append(('dir', 'Because you watched ' + common.shorten(name), yt.url('special/related_videos/?video_id=' + video), 'YouTube', None))
        for name in db.recent_titles(1):
            title, year = meta_lib.split_title(name)
            rows.append(('dir', 'Videos about ' + title, yt.search_url(' '.join(p for p in (title, year) if p)), 'YouTube', None))
        rows += [('dir', title, yt.url(path), 'YouTube', None) for title, path in yt.lists()]
        if followed:
            tiles = []
            for channel in followed:
                url = yt.uploads_url(channel['id'])
                li = common.list_item(
                    {'t': 'folder', 'name': channel['name'], 'url': url, 'img': channel['img'], 'yt': 1},
                    url, 'YouTube', meta='Channel',
                )
                li.setProperty('wide', '1')
                li.setProperty('channel', channel['id'])
                li.setProperty('hint', common.touch_words('OK  Open     Hold OK  Unsubscribe'))
                tiles.append(li)
            rows.append(('items', 'Your Subscriptions', tiles))
        else:
            rows.append(('items', 'Subscriptions', [common.tile(
                'Follow channels in Stream', 'setting', action='subscribe_help',
                meta='No Google account needed',
                plot='Hold OK on any YouTube video and choose Subscribe to channel. New videos from followed channels appear here.',
            )]))
        if not yt.has_key():
            rows.append(('items', 'More from YouTube', [common.tile(
                "Use your YouTube account's own lists", 'setting', action='youtube',
                meta='Needs a Google API key', plot=yt.KEY_HELP,
            )]))
        return rows

    def specs(self, key):
        """Rows for a tab: ('items', title, [ListItem]) or ('dir', title, url, group, only)."""
        if key == 'downloads':
            return self.download_rows()
        if key == 'history':
            return self.history_rows()
        if db.KIDS:
            return self.kids_specs(key)
        u = cat.URLS
        english = db.lang_match('english')
        english_movies = [('dir', 'English Movies', u['english_movies'], 'English', None)] if english else []
        english_tv = [('dir', 'English TV Shows', u['english_tv'], 'English', None)] if english else []
        if key == 'home':
            rows = []
            resume = db.continue_watching(fold=True)
            if resume:
                rows.append(('items', 'Continue Watching', [common.watched_item(e) for e in resume]))
            for title, entries in recs.rows(fetch=True):
                tiles = []
                for e in entries:
                    li = common.entry_item(e, meta=e.get('meta'), suggestion=bool(e.get('suggestion')))
                    if e.get('number'):
                        li.setProperty('number', str(e['number']))
                    if e.get('card'):
                        li.setProperty('card', '1')
                        li.setProperty('logo', '1')
                    tiles.append(li)
                rows.append(('items', title, tiles))
            saved = db.mylist()
            if saved:
                rows.append(('items', 'My List', [common.entry_item(e) for e in saved]))
            return rows
        if key == 'search':
            return self.grouped_search_rows(self.search_query, None)
        if key == 'movies':
            if self.search_query:
                return self.grouped_search_rows(self.search_query, discover.MOVIE_KINDS)
            if self.year_filter:
                return self.grouped_rows(self.year_filter, library.by_year(self.year_filter, discover.MOVIE_KINDS))
            if self.letter_filter:
                label = 'Movies A–Z' if self.letter_filter == 'ALL' else 'Movies · ' + self.letter_filter
                return self.grouped_rows(label, library.by_letter(self.letter_filter, discover.MOVIE_KINDS))
            if self.filter:
                return self.filtered_rows(discover.MOVIE_KINDS)
            movie_rows = self.order_language_rows(self.language_rows(u['movies'], '{0} Movies', ROWS - 2) + english_movies)
            return (movie_rows + [('dir', 'Kids Movies & Shows', u['kids'], 'Kids', None)])[:ROWS]
        if key == 'shows':
            if self.search_query:
                return self.grouped_search_rows(self.search_query, discover.SHOW_KINDS)
            if self.year_filter:
                return self.grouped_rows(self.year_filter, library.by_year(self.year_filter, discover.SHOW_KINDS))
            if self.letter_filter:
                label = 'Shows A–Z' if self.letter_filter == 'ALL' else 'Shows · ' + self.letter_filter
                return self.grouped_rows(label, library.by_letter(self.letter_filter, discover.SHOW_KINDS))
            if self.filter:
                return self.filtered_rows(discover.SHOW_KINDS)
            series = self.order_language_rows(self.language_rows(u['web_series'], '{0} Web Series', 14) + english_tv)
            tv = self.order_language_rows(self.language_rows(u['tv_shows'], '{0} TV Shows', max(4, ROWS - len(series))))
            return (series + tv)[:ROWS]
        if key == 'sports':
            return self.sports_rows(ROWS - 1)
        if key == 'kids':
            return [('dir', 'Kids', u['kids'], 'Kids', None)]
        if key == 'youtube':
            if not yt.installed():
                return [('items', 'YouTube', [common.tile(
                    'Install the YouTube add-on', 'setting', action='youtube',
                    plot="Stream shows YouTube through Kodi's YouTube add-on. Install it from Add-ons > Video add-ons.",
                )])]
            return self.youtube_rows()
        if key == 'mylist':
            saved = db.mylist()
            rows = [('items', 'My List', [common.entry_item(e) for e in saved])] if saved else []
            return rows + self.history_rows()
        if key == 'settings':
            return [('items', 'Settings', self.settings_tiles())]
        if key == 'live':
            langs = [f for f in cat.get_dir(u['live']) if f['t'] == 'folder' and f['name'].lower() != 'sports']
            chosen = db.chosen_languages()
            if chosen:
                kept = [l for l in langs if db.lang_match(l['name'], chosen) or l['name'].lower() == 'kids']
                if any(db.lang_match(l['name'], chosen) for l in kept):
                    langs = kept
            langs = cat.by_affinity(langs)
            saved = cat.state.get('live_lang')
            current = next((l for l in langs if l['name'] == saved), langs[0] if langs else None)
            self.live_langs = langs
            self.active_live_lang = current['name'] if current else ''
            if not current:
                return []
            folders = [f for f in cat.get_dir(current['url']) if f['t'] == 'folder']
            return [
                ('dir', '{0} · {1}'.format(cat.title_case(current['name']), cat.title_case(f['name'])), f['url'], f['name'], None)
                for f in folders[:ROWS]
            ]
        return []

    def load_tab(self, key, focus=True):
        if self.closed:
            return
        audit.event('tab', name=key, free_memory=audit.memory())
        if key != self.tab:
            self.filter = self.year_filter = self.letter_filter = None
            if key != 'search':
                self.search_query = None
        self.tab = key
        self.setProperty('youtube_tab', '1' if key == 'youtube' else '')
        self.token += 1
        self.setProperty('status', 'Loading…')
        self.spawn(self.fill, key, self.token, focus)

    def focus_rows(self, token):
        for _ in range(15):
            if token != self.token or self.closed:
                return
            try:
                self.setFocusId(FIRST_ROW)
                time.sleep(0.1)
                if self.getFocusId() == FIRST_ROW:
                    return
            except Exception:
                time.sleep(0.1)

    def fill(self, key, token, focus):
        def current():
            return token == self.token and not self.closed

        slot = 0
        started = time.time()
        try:
            specs = self.specs(key)[:ROWS]
            with self.ui_lock:
                if not current():
                    return
                self.row_browse = {}
                for n in range(ROWS):
                    self.setProperty('row{0}.title'.format(n), '')
                    self.setProperty('row{0}.wide'.format(n), '')
                    self.setProperty('row{0}.top10'.format(n), '')
                    self.setProperty('row{0}.browse'.format(n), '')
                    self.getControl(FIRST_ROW + n).reset()
                self.show_filters(key)
            for row in specs:
                if not current():
                    return
                browse_label = ''
                browse_target = None
                if row[0] == 'items':
                    title, items = row[1], row[2]
                    if title.startswith('Top 10'):
                        for rank, li in enumerate(items, 1):
                            li.setProperty('rank', str(rank))
                            li.setProperty('eyebrow', 'TOP 10  ·  #{0} TODAY'.format(rank))
                    if title in getattr(self, 'more_entries', {}):
                        group, found_all = self.more_entries[title]
                        browse_label = 'All {0:,} ›'.format(len(found_all))
                        browse_target = ('entries', title, group, found_all)
                else:
                    _, title, url, group, only = row
                    try:
                        raw = cat.get_dir(url)
                    except Exception as e:
                        cat.log('row failed: {0}'.format(e))
                        continue
                    has_more = any(i['t'] in ('next', 'filter', 'search') for i in raw)
                    found = [i for i in raw if i['t'] == only] if only else cat.showable(raw)
                    if not found:
                        continue
                    items = [common.list_item(i, url, group) for i in found[:ROW_LIMIT]]
                    show_see_all = len(found) > ROW_LIMIT or has_more or any(i['t'] == 'folder' for i in found)
                    if show_see_all:
                        for li in items:
                            li.setProperty('row_title', title)
                            li.setProperty('row_url', url)
                        more = common.see_all_tile(title, url, group)
                        if items and all(i.getProperty('wide') for i in items):
                            more.setProperty('wide', '1')
                        items.append(more)
                        browse_label = 'Browse all ›'
                        browse_target = ('dir', title, url, group)
                with self.ui_lock:
                    if not current():
                        return
                    self.getControl(FIRST_ROW + slot).addItems(items)
                    self.setProperty('row{0}.title'.format(slot), title)
                    self.setProperty('row{0}.browse'.format(slot), browse_label)
                    if browse_target is not None:
                        self.row_browse[slot] = browse_target
                    self.setProperty('row{0}.wide'.format(slot), '1' if items and all(i.getProperty('wide') for i in items) else '')
                    self.setProperty('row{0}.top10'.format(slot), '1' if title.startswith('Top 10') and len(items) <= 10 else '')
                    if slot == 0:
                        self.setProperty('status', '')
                if slot == 0 and focus:
                    self.focus_rows(token)
                slot += 1
        except Exception as e:
            cat.log('tab failed: {0}'.format(e))
            audit.error('home.fill ' + key)
        if slot == 0:
            with self.ui_lock:
                if current():
                    empty = {
                        'mylist': 'My List is empty. Hold OK on any title and choose Add to My List.',
                        'movies': 'Nothing found matching this filter yet.',
                        'shows': 'Nothing found matching this filter yet.',
                        'search': 'No matches found. Try a shorter title, a year, or a channel name.',
                        'history': 'Nothing has been played on this profile yet.',
                        'downloads': 'Nothing downloaded yet. Press and hold a movie or episode to Download.',
                        'youtube': yt.KEY_HELP,
                    }
                    self.setProperty('status', empty.get(key, 'Nothing to show. Check that the Sasta TV add-on is signed in.'))
            if key not in ('mylist', 'history', 'downloads'):
                audit.event('empty_listing', screen='tab:' + key, filter=self.filter or self.search_query or '')
            return
        audit.event('tab_loaded', tab=key, rows=slot, ms=int((time.time() - started) * 1000), filter=self.filter or self.search_query or '')
        for n in range(slot):
            if not current():
                return
            common.enrich(self.getControl(FIRST_ROW + n), current, 12, self.ui_lock)

    def settle_on_tab(self):
        monitor = xbmc.Monitor()
        try:
            while not self.closed:
                key, since = self.pending
                if time.time() - since >= 0.4:
                    if key != self.tab:
                        self.load_tab(key, focus=False)
                    return
                if monitor.waitForAbort(0.1):
                    return
        finally:
            self.settling = False

    def search(self):
        if self.tab == 'youtube':
            kind, val = search_dialog.open_search('Search YouTube', youtube_mode=True)
            if kind == 'query' and val:
                db.log_event('searched', val, 'YouTube')
                if grid_page.open_grid('YouTube: \u201c{0}\u201d'.format(val), url=yt.search_url(val), group='YouTube'):
                    self.go_home()
            return
        if db.KIDS:
            kind, val = search_dialog.open_search('Search kids movies and shows', kinds=('Kids',))
            if kind == 'item' and val is not None:
                if title_page.activate(val, (), category=False):
                    self.go_home()
                return
            if kind != 'query' or not val:
                return
            db.log_event('searched', val, 'Kids')
            hits = cat.rank_results(val, cat.search(val))
            if grid_page.open_grid('Results for “{0}”'.format(val), entries=hits, group='Kids'):
                self.go_home()
            return
        if self.tab == 'shows':
            prompt = 'Search shows, web series, or channels'
            target_tab = 'shows'
            kinds = discover.SHOW_KINDS
        elif self.tab == 'movies':
            prompt = 'Search movies by title or year'
            target_tab = 'movies'
            kinds = discover.MOVIE_KINDS
        else:
            prompt = 'Search movies, shows, or channels'
            target_tab = 'search'
            kinds = None
        kind, val = search_dialog.open_search(prompt, initial=self.search_query or '', kinds=kinds)
        if kind == 'item' and val is not None:
            if common.is_title(val):
                if title_page.open_title(val):
                    self.go_home()
            elif title_page.activate(val, (), category=False):
                self.go_home()
            return
        if kind != 'query' or not val:
            return
        db.log_event('searched', val, None, target_tab)
        self.search_query = val.strip()
        self.filter = self.year_filter = self.letter_filter = None
        self.load_tab(target_tab, focus=True)

    def browse_picker(self, mode):
        if mode == 'movies':
            items = library.movie_sections()
            heading = 'Browse Movie Sections'
        else:
            items = library.show_groups()
            heading = 'Browse Show Groups & Channels'
        if not items:
            common.notify('No sections available yet')
            return
        picked = dialogs.select_dialog(heading, [it['label'] for it in items], subheading='Choose a section to open')
        if picked < 0:
            return
        chosen = items[picked]
        audit.event('browse_group', mode=mode, title=chosen['title'])
        if grid_page.open_grid(chosen['title'], url=chosen['url'], group=chosen['group']):
            self.go_home()

    def refresh_recommendations(self):
        busy = xbmcgui.DialogProgressBG()
        busy.create('Stream', 'Building recommendations…')
        try:
            cat.warm_index()
            meta_lib.warm(40)
            made = ai.recommend(cat.top_groups(), force=True, pool=recs.pool_for_model())
            recs.rows(force=True)
        except Exception as e:
            made = False
            cat.log('recommend failed: {0}'.format(e))
        finally:
            busy.close()
        return made

    def run_setting(self, action):
        if action in ('open_mylist', 'open_history'):
            self.load_tab(action[5:])
            return
        if action == 'send_log':
            if xbmcgui.Dialog().yesno('Stream', 'Send the latest activity log to the developer?\nIt includes what was opened and played on this profile.'):
                note = xbmcgui.Dialog().input('What went wrong? (optional)')
                _, message = report.send('sent by viewer', note, manual=True)
                xbmcgui.Dialog().ok('Stream', message)
        elif action == 'log':
            xbmcgui.Dialog().textviewer('Stream activity log', audit.tail(250) or 'The log is empty.')
        elif action == 'switch':
            self.switch = True
            self.close()
        elif action == 'profile':
            if setup_flow.onboarding(False):
                self.refresh_recommendations()
                self.go_home()
        elif action == 'ratings':
            entries = [dict(e, meta='Liked') for e in db.rated(1)] + [dict(e, meta='Disliked') for e in db.rated(-1)]
            if grid_page.open_grid('Liked and disliked titles', entries=entries):
                self.go_home()
        elif action == 'keys':
            xbmcaddon.Addon('script.stream').openSettings()
        elif action == 'pin':
            self.set_kids_pin()
        elif action == 'reset':
            dialog = xbmcgui.Dialog()
            if dialog.yesno('Start fresh', 'Erase every profile on this device, with all watch history, My List, likes, '
                                           'recommendations and setup answers?\nThis cannot be undone.', nolabel='Keep everything', yeslabel='Erase'):
                if dialog.yesno('Start fresh', 'Last check: erase everything and run the first-time setup again?',
                                nolabel='Keep everything', yeslabel='Erase everything'):
                    setup_flow.reset_everything()
                    common.notify('Everything erased. Setting up from the start…', 4000)
                    self.reset = True
                    self.close()
        elif action == 'youtube':
            yt.open_settings()
        elif action == 'subscribe_help':
            xbmcgui.Dialog().ok('Stream', 'Hold OK on any YouTube video and choose Subscribe to channel.\n'
                                          'New videos from the channels you follow then appear on the YouTube tab and on Home. '
                                          'No Google account or key is needed.')
        elif action == 'refresh':
            made = self.refresh_recommendations()
            source = db.meta('recs', {}).get('source', 'local')
            xbmcgui.Dialog().ok(
                'Stream',
                'Recommendations updated ({0}).'.format(
                    ai.engine_name(source) or 'using your languages and likes; no model is set up or it did not respond'
                ) if made else 'Could not build recommendations. The catalogue index is empty or Kodi could not reach Sasta TV.',
            )
            self.go_home()
        elif action == 'clear_recs':
            db.clear_suggestions()
            db.set_meta('recs', {})
            common.notify('Recommendations cleared')
        elif action == 'clear_history' and xbmcgui.Dialog().yesno('Stream', 'Clear all watch history and resume points?'):
            db.clear_history()
            common.notify('Watch history cleared')
        elif action == 'library':
            count, done, total, now = library.status()
            text = '{0:,} titles saved on this device.[CR]{1} of {2} sections fully read.'.format(count, done, total)
            if now:
                text += '[CR]Reading now: ' + now
            if xbmcgui.Dialog().yesno('Stream', text + '[CR][CR]Rebuild the library from the first page?', nolabel='Close', yeslabel='Rebuild'):
                library.rebuild()
                common.notify('Library will be rebuilt in the background')

    def library_note(self):
        count, done, total, _ = library.status()
        if not total:
            return 'Building…'
        return '{0:,} titles{1}'.format(count, '' if done == total else ' · building')

    def set_kids_pin(self):
        dialog = xbmcgui.Dialog()
        profiles = db.list_profiles()
        kids = [p for p in profiles if p.get('kids')]
        if not kids:
            if dialog.yesno('Stream', 'There is no kids profile yet. Add one now?'):
                if setup_flow.add_profile():
                    common.notify('Profile added')
            return
        which = kids[0] if len(kids) == 1 else None
        if which is None:
            choice = dialogs.select_dialog('Which kids profile?', [p['name'] for p in kids])
            if choice < 0:
                return
            which = kids[choice]
        pin = dialog.input('PIN for leaving {0} (leave empty to remove the PIN)'.format(which['name']), type=xbmcgui.INPUT_NUMERIC)
        for p in profiles:
            if p['id'] == which['id']:
                p['pin'] = pin or ''
        db.save_profiles(profiles)
        if common.CURRENT['profile'] and common.CURRENT['profile']['id'] == which['id']:
            common.CURRENT['profile']['pin'] = pin or ''
        common.notify('PIN set for ' + which['name'] if pin else 'PIN removed from ' + which['name'])
        self.load_tab('settings')

    def may_leave(self):
        profile = common.CURRENT['profile'] or {}
        if not (profile.get('kids') and profile.get('pin')):
            return True
        common.BUSY['on'] = True
        try:
            entered = xbmcgui.Dialog().input('PIN to leave ' + profile['name'], type=xbmcgui.INPUT_NUMERIC)
        finally:
            common.BUSY['on'] = False
        if entered == profile['pin']:
            return True
        if entered:
            common.notify('Wrong PIN')
        return False

    def billboard(self):
        if common.TOUCH:
            return
        monitor = xbmc.Monitor()
        while not self.closed and not monitor.waitForAbort(6):
            if (self.tab != 'home' or common.BUSY['on'] or common.OPEN['grids']
                    or xbmc.getGlobalIdleTime() < common.IDLE_AFTER
                    or player.PLAYER.isPlaying() or xbmcgui.getCurrentWindowDialogId() != 9999):
                continue
            row = next((FIRST_ROW + n for n in range(ROWS) if self.getProperty('row{0}.title'.format(n)).startswith('Top Picks')), None)
            if row is None:
                row = next((FIRST_ROW + n for n in range(ROWS) if self.getProperty('row{0}.title'.format(n)).endswith(('Movies', 'Web Series'))), None)
            if row is None:
                continue
            with self.ui_lock:
                if self.closed or xbmc.getGlobalIdleTime() < common.IDLE_AFTER:
                    continue
                try:
                    control = self.getControl(row)
                    if not control.size():
                        continue
                    if self.getFocusId() != row:
                        self.setFocusId(row)
                    control.selectItem((control.getSelectedPosition() + 1) % control.size())
                except Exception:
                    continue

    def step_rows(self, step, focus):
        rows = [FIRST_ROW + n for n in range(ROWS) if self.getProperty('row{0}.title'.format(n))]
        if not rows:
            return
        if focus in rows:
            at = rows.index(focus) + step
        else:
            at = 0 if step > 0 else -1
        try:
            self.setFocusId(TABS_ID if at < 0 else rows[min(at, len(rows) - 1)])
        except Exception:
            pass

    def selected_tab(self):
        li = self.getControl(TABS_ID).getSelectedItem()
        return li.getProperty('key') if li else None

    def play_trailer_of(self, control_id):
        li = self.getControl(control_id).getSelectedItem()
        if li and common.is_title(li):
            common.BUSY['on'] = True
            try:
                player.watch_trailer(li)
            finally:
                common.BUSY['on'] = False

    def onClick(self, control_id):
        if control_id == CLOSE_ID:
            if self.may_leave():
                self.close()
        elif control_id == SEARCH_ID:
            self.search()
        elif control_id == GEAR_ID:
            self.load_tab('settings')
        elif control_id == FILTER_ID:
            li = self.getControl(FILTER_ID).getSelectedItem()
            if li is not None:
                choice = li.getProperty('genre') or ''
                if self.tab == 'live':
                    cat.state['live_lang'] = choice
                    cat.save_state()
                    self.active_live_lang = choice
                    self.setProperty('filter', choice)
                    self.load_tab('live', focus=False)
                    return
                kinds = discover.MOVIE_KINDS if self.tab == 'movies' else discover.SHOW_KINDS
                section_name = 'Movies' if self.tab == 'movies' else 'Shows'
                if choice == '__home__':
                    self.go_home()
                elif choice == '__browse__':
                    self.browse_picker(self.tab)
                elif choice == '__browse_movies__':
                    self.browse_picker('movies')
                elif choice == '__browse_shows__':
                    self.browse_picker('shows')
                elif choice == '__year__':
                    years = library.years_for(kinds)
                    if not years:
                        common.notify('No years indexed yet — still building library')
                        return
                    labels = ['{0}  ({1:,})'.format(y, n) for y, n in years]
                    picked = dialogs.select_dialog('Browse {0} by Year'.format(section_name), labels, subheading='Newest releases first')
                    if picked < 0:
                        return
                    self.year_filter = years[picked][0]
                    self.filter = self.letter_filter = self.search_query = None
                    audit.event('filter_year', tab=self.tab, year=self.year_filter)
                    self.load_tab(self.tab, focus=False)
                elif choice == '__az__':
                    letters = library.letters_for(kinds)
                    if not letters:
                        common.notify('No titles indexed yet — still building library')
                        return
                    labels = ['{0}  ({1:,})'.format('All A–Z' if ch == 'ALL' else ch, n) for ch, n in letters]
                    picked = dialogs.select_dialog('Browse {0} A–Z'.format(section_name), labels, subheading='Alphabetical index')
                    if picked < 0:
                        return
                    self.letter_filter = letters[picked][0]
                    self.filter = self.year_filter = self.search_query = None
                    audit.event('filter_az', tab=self.tab, letter=self.letter_filter)
                    self.load_tab(self.tab, focus=False)
                elif choice == '__find__':
                    self.search()
                else:
                    self.filter = choice or None
                    self.year_filter = self.letter_filter = self.search_query = None
                    audit.event('filter', tab=self.tab, genre=self.filter or 'All')
                    if self.filter:
                        db.log_event('browsed', self.filter, None, self.tab)
                    self.load_tab(self.tab, focus=False)
        elif BROWSE_FIRST <= control_id < BROWSE_FIRST + ROWS:
            target = getattr(self, 'row_browse', {}).get(control_id - BROWSE_FIRST)
            if target:
                mode = target[0]
                audit.event('browse_all', tab=self.tab, row=target[1], via='header')
                if mode == 'dir':
                    _, title, url, group = target
                    if grid_page.open_grid(title, url=url, group=group):
                        self.go_home()
                else:
                    _, title, group, found = target
                    if grid_page.open_grid(title, entries=found, group=group):
                        self.go_home()
                common.NAV['home'] = False
        elif control_id == PROFILE_ID:
            if self.may_leave():
                self.switch = True
                self.close()
        elif control_id == TABS_ID:
            key = self.selected_tab()
            self.pending = (key, 0)
            if key == self.tab and self.getProperty('row0.title'):
                self.focus_rows(self.token)
            else:
                self.load_tab(key)
        elif FIRST_ROW <= control_id < FIRST_ROW + ROWS:
            control = self.getControl(control_id)
            li = control.getSelectedItem()
            if li is None or grid_page.first_tap(self, control, li):
                return
            kind = li.getProperty('t')
            audit.event('click', tab=self.tab, kind=kind, label=(li.getLabel() or '')[:80])
            if kind == 'download':
                player.play_download(li)
                return
            if kind == 'lang':
                cat.state['live_lang'] = li.getProperty('lang')
                cat.save_state()
                self.load_tab('live')
            elif kind == 'more':
                more_key = li.getProperty('more_key')
                if more_key in getattr(self, 'more_entries', {}):
                    group, found = self.more_entries[more_key]
                    if grid_page.open_grid(more_key, entries=found, group=group):
                        self.go_home()
            elif kind == 'setting':
                self.run_setting(li.getProperty('action'))
            elif common.is_title(li):
                if title_page.open_title(li):
                    self.go_home()
            elif title_page.activate(li):
                self.go_home()
            elif kind == 'play' and li.getProperty('series') and player.PLAYER.isPlaying():
                self.spawn(player.autoplay_after, li, self)
            common.NAV['home'] = False

    def onAction(self, action):
        if getattr(self, 'closed', False) or common.BUSY['on']:
            return
        try:
            focus = self.getFocusId()
        except Exception:
            focus = 0
        code = action.getId()
        self.touched = True
        if common.TOUCH:
            if code == common.ACTION_RIGHT_CLICK:
                code = common.ACTION_CONTEXT
            elif code in common.SWIPE_UP or code in common.SWIPE_DOWN:
                self.step_rows(1 if code in common.SWIPE_UP else -1, focus)
                return
            elif code in common.ACTION_MOUSE:
                return
        if focus == 0 and code not in common.ACTION_BACK:
            try:
                self.setFocusId(FIRST_ROW if self.getProperty('row0.title') else TABS_ID)
            except Exception:
                pass
            return
        if code in common.ACTION_BACK:
            if player.stop_if_playing_behind():
                return
            if focus == FILTER_ID and self.tab in ('movies', 'shows') and (self.filter or self.year_filter or self.letter_filter or self.search_query):
                self.filter = self.year_filter = self.letter_filter = self.search_query = None
                self.load_tab(self.tab, focus=False)
                return
            if focus not in TOP_BAR:
                self.setFocusId(TABS_ID)
            elif self.tab != 'home':
                self.go_home(focus=False)
            else:
                common.BUSY['on'] = True
                try:
                    leave = dialogs.select_dialog('Exit Stream?', ['Stay in Stream', 'Exit to Kodi'], subheading='Return to Kodi home screen') == 1
                finally:
                    common.BUSY['on'] = False
                if leave and self.may_leave():
                    self.close()
        elif code == common.ACTION_CONTEXT and FIRST_ROW <= focus < FIRST_ROW + ROWS:
            li = self.getControl(focus).getSelectedItem()
            if li and li.getProperty('t') in ('play', 'folder', 'download'):
                common.BUSY['on'] = True
                try:
                    result = dialogs.context_menu(li, False, title_page.open_title, grid_page.open_grid, title_page.activate)
                finally:
                    common.BUSY['on'] = False
                if result == 'home':
                    self.go_home()
                elif result == 'changed' and self.tab in ('home', 'mylist', 'youtube', 'history', 'downloads'):
                    self.load_tab(self.tab)
        elif code == common.ACTION_INFO and FIRST_ROW <= focus < FIRST_ROW + ROWS:
            self.play_trailer_of(focus)
        elif code == common.ACTION_DELETE and FIRST_ROW <= focus < FIRST_ROW + ROWS:
            if common.remove_from_continue_watching(self.getControl(focus).getSelectedItem()):
                self.load_tab(self.tab)
        elif focus == TABS_ID and code in (common.ACTION_LEFT, common.ACTION_RIGHT):
            key = self.selected_tab()
            if key:
                self.pending = (key, time.time())
                if not self.settling:
                    self.settling = True
                    self.spawn(self.settle_on_tab)


def run():
    """One session: pick a profile, show the home screen, repeat while the viewer switches profile."""
    if audit.session_start():
        threading.Thread(target=report.send, args=('session ended unexpectedly',), daemon=True).start()
    if audit.NEW['install']:
        threading.Thread(target=report.send, args=('new install',), kwargs={'with_log': False, 'limited': False}, daemon=True).start()
    current = None
    remembered = db.last_profile()
    while True:
        if current is None and remembered:
            profile, remembered = remembered, None
            current = common.CURRENT['profile'] = profile
            audit.event('profile', kids=bool(profile.get('kids')), remembered=True)
            db.use_profile(profile)
            cat.load_state()
            window = Home(common.skin('home'), ADDON_PATH, 'Default', '1080i')
            xbmcgui.Window(10000).setProperty('script.stream.running', str(time.time()))
            audit.event('window_open')
            try:
                window.doModal()
            finally:
                xbmcgui.Window(10000).clearProperty('script.stream.running')
            audit.event('window_closed')
            again = getattr(window, 'switch', False)
            fresh = getattr(window, 'reset', False)
            window.finish()
            del window
            if fresh:
                current, remembered = None, None
                continue
            if not again:
                break
            continue
        if current and current.get('kids') and current.get('pin'):
            if xbmcgui.Dialog().input('PIN to leave ' + current['name'], type=xbmcgui.INPUT_NUMERIC) != current['pin']:
                common.notify('Wrong PIN')
                profile = current
            else:
                profile = setup_flow.choose_profile(True) or current
        else:
            profile = setup_flow.choose_profile(force=current is not None)
            if profile is None:
                if current is None:
                    break
                profile = current
        current = common.CURRENT['profile'] = profile
        db.remember_profile(profile)
        audit.event('profile', kids=bool(profile.get('kids')))
        db.use_profile(profile)
        cat.load_state()
        if not profile.get('kids') and db.meta('profile') is None:
            setup_flow.onboarding(True)
        window = Home(common.skin('home'), ADDON_PATH, 'Default', '1080i')
        xbmcgui.Window(10000).setProperty('script.stream.running', str(time.time()))
        audit.event('window_open')
        try:
            window.doModal()
        finally:
            xbmcgui.Window(10000).clearProperty('script.stream.running')
        audit.event('window_closed')
        again = getattr(window, 'switch', False)
        fresh = getattr(window, 'reset', False)
        window.finish()
        audit.event('workers_stopped')
        del window
        if fresh:
            current, remembered = None, None
            continue
        if not again:
            break
    cat.flush()
    audit.session_end()


if __name__ == '__main__':
    home = xbmcgui.Window(10000)
    opened = home.getProperty('script.stream.running')
    try:
        cat.rpc('Addons.GetAddonDetails', {'addonid': 'plugin.video.sastatv'})
        sasta = True
    except Exception:
        sasta = False
    if sys.argv[1:2] == ['youtube']:
        yt.open_settings()
    elif not sasta:
        xbmcgui.Dialog().ok('Stream', 'Install the Sasta TV add-on and sign in to it first.')
    elif opened and time.time() - float(opened) < 12 * 3600:
        common.notify('Stream is already open')
    else:
        try:
            run()
        except Exception:
            audit.error('main')
