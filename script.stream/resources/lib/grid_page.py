# Full-screen Netflix Browse grid and episode list window.
import threading
import time

import xbmc
import xbmcgui

import audit
import catalogue as cat
import common
import db
import dialogs
import meta as meta_lib
import player
import search_dialog
import title_page


def first_tap(window, control, li):
    """Touch: movies and shows open their own page on the first tap."""
    return False


def open_grid(title, url=None, entries=None, group=None, trail=(), plot=''):
    """Show a full-screen grid. Returns True when the viewer chose Home, so callers can close too."""
    audit.event('open', screen=title)
    win = Grid(common.skin('grid'), common.ADDON_PATH, 'Default', '1080i')
    win.setup(title, url, entries, group, trail, plot)
    was_busy, common.BUSY['on'] = common.BUSY['on'], False
    common.OPEN['grids'] += 1
    try:
        win.doModal()
    finally:
        common.BUSY['on'] = was_busy
        common.OPEN['grids'] -= 1
    win.finish()
    del win
    return common.NAV['home']


class Grid(xbmcgui.WindowXML):
    def setup(self, title, url, entries, group, trail, plot=''):
        self.title, self.url, self.entries, self.group, self.trail = title, url, entries, group, tuple(trail)
        self.plot = plot
        self.next_url = None
        self.seen_urls = set()
        self.seen_keys = set()
        self.loading = False
        self.ready = False
        self.closed = False
        self.workers = []
        self.ui_lock = threading.Lock()
        self.armed = None

    def spawn(self, target, *args):
        self.workers = [t for t in self.workers if t.is_alive()]
        thread = threading.Thread(target=target, args=args, daemon=True)
        self.workers.append(thread)
        thread.start()

    def pager(self):
        """Touch: fetch the next page when the last screenful comes into view."""
        monitor = xbmc.Monitor()
        while not self.closed and not monitor.waitForAbort(1):
            if not self.next_url or self.loading or self.view not in (common.PANEL, common.EPISODE_LIST):
                continue
            try:
                pages = int(xbmc.getInfoLabel('Container({0}).NumPages'.format(self.view)) or 0)
                page = int(xbmc.getInfoLabel('Container({0}).CurrentPage'.format(self.view)) or 0)
            except ValueError:
                continue
            if pages and page >= pages - 1:
                url, self.next_url = self.next_url, None
                self.load(url)

    def finish(self):
        self.closed = True
        for thread in self.workers:
            thread.join(3)

    def home_tile(self):
        return common.list_item({'t': 'home', 'name': 'Home'}, '', meta='Back to the home screen')

    def onInit(self):
        if self.ready:
            return
        self.ready = True
        self.setProperty('kids', '1' if db.KIDS else '')
        self.setProperty('title', ' · '.join(self.trail) if self.trail else self.title)
        self.panel = self.getControl(common.PANEL)
        self.view = common.PANEL
        self.episodes = False
        if self.entries is not None:
            items = [self.home_tile()]
            items += [common.entry_item(e, meta=e.get('meta'), suggestion=bool(e.get('suggestion'))) for e in self.entries]
            self.panel.addItems(items)
            self.setProperty('status', '{0} titles'.format(len(self.entries)) if self.entries else 'Nothing here')
            self.spawn(common.watch_visibility, self)
            self.setFocusId(self.view)
            if self.entries:
                self.panel.selectItem(1)
                self.spawn(common.enrich, self.panel, lambda: not self.closed, 24, self.ui_lock, 1)
            return
        self.setProperty('status', 'Loading…')
        self.spawn(self.load, self.url)
        self.spawn(common.watch_visibility, self)
        if common.TOUCH:
            self.spawn(self.pager)

    def title_items(self, url, titles):
        """Build tiles for a listing. Inside a show, episodes are put in order and marked with their progress."""
        series = self.trail[0] if self.trail else None
        is_eps = bool(series) and bool(titles) and all(i['t'] == 'play' for i in titles)
        self.episodes = is_eps
        reversed_order = False
        if is_eps and not self.next_url:
            reversed_order = len(titles) > 10
            titles = sorted(titles, key=lambda i: cat.natural_key(i['name']), reverse=reversed_order)
        marks = db.progress_for([db.play_key(i) for i in titles]) if is_eps else {}
        out, upnext = [], None
        last_played = db.last_played([db.play_key(i) for i in titles]) if is_eps else None
        for n, i in enumerate(titles):
            if last_played and db.play_key(i) == last_played[0]:
                if not last_played[1]:
                    upnext = n
                else:
                    upnext = max(0, n - 1) if reversed_order else min(n + 1, len(titles) - 1)
        for n, i in enumerate(titles):
            position, duration, done = marks.get(db.play_key(i), (0, 0, False))
            note = None
            if done:
                note = 'Watched'
            elif position > 30:
                note = 'Resume from ' + common.clock(position)
            if is_eps and not done and upnext is None:
                upnext = n
            label = ('✓  ' + i['name']) if done else None
            if series and self.plot and (i['t'] == 'folder' or not i.get('plot')):
                i = dict(i, plot=self.plot)
            percent = int(100 * position / duration) if (duration and position > 30 and not done) else 0
            out.append(common.list_item(
                i, url, self.group or self.title, meta=note, label=label,
                series=series if is_eps else None,
                progress=max(1, percent) if percent or (position > 30 and not done) else 0,
            ))
            if is_eps and len(self.trail) > 1:
                out[-1].setProperty('season', self.trail[1])
        if not is_eps and series and len(self.trail) == 1:
            season = (db.meta('last:' + series) or {}).get('season')
            data = meta_lib.lookup(series, True, fetch=False, lang=self.group or '')
            for n, i in enumerate(titles):
                if season and i['name'] == season:
                    upnext = n
                if i['t'] == 'folder':
                    out[n].setProperty('show', series)
                    out[n].setProperty('trailer', 'find')
                    common.apply_details(out[n], data)
        return out, upnext

    def load(self, url):
        try:
            self.load_page(url)
        except Exception:
            audit.error('grid.load')
            self.loading = False

    def load_page(self, url):
        if not url or url in self.seen_urls:
            return
        self.loading = True
        self.seen_urls.add(url)
        first_page = self.panel.size() == 0
        started = time.time()
        if not first_page:
            self.setProperty('status', 'Loading more…')
        try:
            items = cat.get_dir(url)
        except Exception as e:
            audit.event('load_failed', screen=self.title, page=len(self.seen_urls), ms=int((time.time() - started) * 1000), reason=str(e)[:200])
            if self.closed:
                return
            self.seen_urls.discard(url)
            if first_page:
                self.setProperty('status', 'Could not load: {0}'.format(e))
                if self.panel.size() == 0:
                    self.panel.addItems([self.home_tile()])
                    self.setFocusId(self.view)
            else:
                self.next_url = url
                self.setProperty('status', '')
            self.loading = False
            return
        if self.closed:
            return
        nxt = [i for i in items if i['t'] == 'next']
        self.next_url = nxt[0]['url'] if nxt and nxt[0]['url'] not in self.seen_urls else None
        shown = []
        if first_page:
            shown.append(self.home_tile())
            for extra in [i for i in items if i['t'] in ('search', 'filter')]:
                label = 'Search in ' + self.title if extra['t'] == 'search' else cat.title_case(extra['name'])
                shown.append(common.list_item(dict(extra, name=label, plot=''), url, self.group))
        raw_titles = []
        for i in cat.showable(items):
            key = (i['t'], i.get('url') or i['name'])
            if key not in self.seen_keys:
                self.seen_keys.add(key)
                raw_titles.append(i)
        titles, upnext = self.title_items(url, raw_titles)
        if first_page and self.episodes:
            self.setProperty('mode', 'list')
            self.panel = self.getControl(common.EPISODE_LIST)
            self.view = common.EPISODE_LIST
        first_title = len(shown)
        shown += titles
        with self.ui_lock:
            if self.closed:
                return
            before_size = self.panel.size()
            if first_page and titles and all(t.getProperty('wide') for t in titles):
                self.setProperty('wide', '1')
            position = self.panel.getSelectedPosition()
            self.panel.addItems(shown)
            if not first_page and position >= 0:
                self.panel.selectItem(position)
        has_entries = bool(titles) or len(shown) > 1
        self.setProperty('status', '' if has_entries or not first_page else 'Nothing here')
        took_ms = int((time.time() - started) * 1000)
        audit.event('grid_loaded', screen=self.title, page=len(self.seen_urls), items=len(titles),
                    ms=took_ms, source=cat.LAST_SOURCE.get(url, 'unknown'))
        if first_page and not has_entries:
            audit.event('empty_listing', screen=self.title, url=url[:160])
        if first_page:
            self.setFocusId(self.view)
            if titles:
                self.select_when_ready(first_title + (upnext or 0))
                if upnext:
                    self.setProperty('status', 'Up next: ' + titles[upnext].getProperty('name'))
            elif len(shown) > 1:
                self.select_when_ready(1)
        self.loading = False
        if titles:
            common.enrich(self.panel, lambda: not self.closed and not self.loading, 24, self.ui_lock, start=before_size)

    def select_when_ready(self, index):
        for _ in range(12):
            if self.closed:
                return
            try:
                self.panel.selectItem(index)
                if self.panel.getSelectedPosition() == index and self.getFocusId() == self.view:
                    return
                self.setFocusId(self.view)
            except Exception:
                pass
            time.sleep(0.1)

    def refresh_marks(self):
        if self.closed or not self.trail or self.entries is not None or self.next_url:
            return
        try:
            items = cat.get_dir(self.url)
        except Exception:
            return
        titles, upnext = self.title_items(self.url, cat.showable(items))
        if self.closed or not titles or not all(t.getProperty('t') == 'play' for t in titles):
            return
        with self.ui_lock:
            if self.closed:
                return
            self.panel.reset()
            self.panel.addItems([self.home_tile()] + titles)
        self.select_when_ready(1 + (upnext or 0))
        if upnext:
            self.setProperty('status', 'Up next: ' + titles[upnext].getProperty('name'))

    def close(self):
        if not self.closed:
            self.closed = True
            xbmcgui.WindowXML.close(self)

    def leave_if_home(self, go_home):
        if go_home:
            self.close()

    @common.exclusive
    def onClick(self, control_id):
        if control_id == common.BACK_ID:
            if not player.stop_if_playing_behind():
                self.close()
            return
        if control_id not in (common.PANEL, common.EPISODE_LIST) or self.loading:
            return
        li = self.panel.getSelectedItem()
        if li is None or first_tap(self, self.panel, li):
            return
        kind = li.getProperty('t')
        if kind == 'home':
            common.NAV['home'] = True
            self.close()
        elif kind == 'search':
            res_kind, val = search_dialog.open_search('Search in ' + self.title)
            if res_kind == 'item' and val is not None:
                self.leave_if_home(title_page.activate(val, self.trail))
            elif res_kind == 'query' and val:
                db.log_event('searched', val, self.group)
                self.leave_if_home(open_grid(
                    '“{0}” in {1}'.format(val, self.title),
                    url=li.getProperty('url') + cat.quote(val, safe=''),
                    group=self.group,
                ))
        elif kind == 'filter':
            self.leave_if_home(open_grid(li.getLabel(), url=li.getProperty('url'), group=self.group))
        elif common.is_title(li):
            self.leave_if_home(title_page.open_title(li))
        elif kind == 'play':
            player.start(li)
            if player.PLAYER.isPlaying():
                self.spawn(self.after_playback, li)
        else:
            self.leave_if_home(title_page.activate(li, self.trail))

    def after_playback(self, li):
        player.autoplay_after(li, self)
        if self.closed:
            return
        self.loading = True
        try:
            self.refresh_marks()
        finally:
            self.loading = False

    def onAction(self, action):
        if self.closed or common.BUSY['on']:
            return
        if action.getId() in common.ACTION_BACK:
            if not player.stop_if_playing_behind():
                self.close()
            return
        if not self.ready or self.loading:
            return
        if action.getId() == common.ACTION_CONTEXT or (common.TOUCH and action.getId() == common.ACTION_RIGHT_CLICK):
            li = self.panel.getSelectedItem()
            common.BUSY['on'] = True
            try:
                result = dialogs.context_menu(li, True, title_page.open_title, open_grid, title_page.activate) if li else None
            finally:
                common.BUSY['on'] = False
            if result == 'home':
                common.NAV['home'] = True
                self.close()
            return
        if action.getId() == common.ACTION_DELETE:
            li = self.panel.getSelectedItem()
            if common.remove_from_continue_watching(li):
                keep = [self.panel.getListItem(n) for n in range(self.panel.size()) if n != self.panel.getSelectedPosition()]
                self.panel.reset()
                self.panel.addItems(keep)
            return
        if action.getId() == common.ACTION_INFO:
            li = self.panel.getSelectedItem()
            if li and (common.is_title(li) or li.getProperty('show')):
                common.BUSY['on'] = True
                try:
                    player.watch_trailer(li)
                finally:
                    common.BUSY['on'] = False
            return
        if self.next_url and self.panel.getSelectedPosition() >= self.panel.size() - 14:
            url, self.next_url = self.next_url, None
            self.spawn(self.load, url)
