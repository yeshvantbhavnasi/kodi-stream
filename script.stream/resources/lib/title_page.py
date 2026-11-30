# A movie's or show's dedicated Netflix-style title page: full-bleed backdrop, structured facts,
# cast, action buttons (Play/Resume, Trailer, My List, Like, Dislike), language switcher,
# and either seasons + episode stills or More Like This.
import re
import threading

import xbmcgui

import audit
import catalogue as cat
import common
import db
import dialogs
import discover
import episodes
import meta as meta_lib
import player
import recs

PLAY_B, TRAILER_B, LIST_B, LIKE_B, DISLIKE_B = 301, 302, 303, 304, 305
SEASONS_ID, EPISODES_ID, ALIKE_ID, LANGS_ID = 310, 320, 330, 340
SEASON_LIKE = re.compile(
    r'\b(season|series|part|vol|volume|chapter|specials|episodes|'
    r'january|february|march|april|may|june|july|august|september|october|november|december)\b|\d',
    re.I,
)


def activate(li, trail=(), category=False):
    """Click handling shared by the home rows, grids, and menus. Returns True when the viewer asked for Home."""
    import grid_page
    kind = li.getProperty('t')
    if kind == 'folder':
        name = li.getProperty('name') or li.getLabel()
        url = li.getProperty('url')
        is_cat = category or li.getLabel() == 'See all ›' or cat.is_category(url)
        inside_show = False if is_cat else (bool(trail) or 'sdirurl=' in (url or ''))
        return grid_page.open_grid(
            name,
            url=url,
            group=li.getProperty('group') or None,
            trail=tuple(trail) + (name,) if inside_show else (),
            plot=li.getProperty('plot') if inside_show else '',
        )
    if kind == 'play':
        player.start(li)
    return False


def open_title(li, trail=()):
    """Show a movie's or show's page. Returns True when the viewer chose Home, so callers can close too."""
    audit.event('open', screen=li.getProperty('name') or li.getLabel())
    win = TitlePage(common.skin('title'), common.ADDON_PATH, 'Default', '1080i')
    win.setup(li)
    was_busy, common.BUSY['on'] = common.BUSY['on'], False
    common.OPEN['grids'] += 1
    try:
        win.doModal()
    finally:
        common.BUSY['on'] = was_busy
        common.OPEN['grids'] -= 1
    win.finish()
    fallback = win.fallback
    del win
    if fallback:
        return activate(li, (), category=True)  # channel or category folder: open as a listing
    return common.NAV['home']


def episode_label(name, number, info):
    """'3. Kishkindha Bound' when the episode's name is known; the provider's 'Episode 3' otherwise."""
    return episodes.describe(number, info, common.quality_of(name)[0])


class TitlePage(xbmcgui.WindowXML):
    def setup(self, li):
        self.li = li
        self.name = li.getProperty('name') or li.getLabel()
        self.show = li.getProperty('t') == 'folder'
        self.url, self.parent, self.group = li.getProperty('url'), li.getProperty('parent'), li.getProperty('group') or None
        self.data = {}
        self.seasons = []            # [(label, url)] for a show
        self.season = None           # the label of the season whose episodes are on screen
        self.episode_items = []      # the ListItems of that season, in order
        self.next_episodes_url = None
        self.episode_urls = set()
        self.seen_episode_keys = set()
        self.known_episodes = {}
        self.loading_more = False
        self.versions = []           # other language copies of this film, Telugu first when one exists
        self.version_index = 0
        self.version_token = 0       # bumped when the viewer switches language, so a slower load is dropped
        self.fallback = False        # set when the folder turns out to list shows rather than seasons
        self.ready = self.closed = False
        self.loading = 0
        self.workers = []
        self.ui_lock = threading.Lock()

    def spawn(self, target, *args):
        self.workers = [t for t in self.workers if t.is_alive()]
        thread = threading.Thread(target=target, args=args, daemon=True)
        self.workers.append(thread)
        thread.start()

    def finish(self):
        self.closed = True
        for thread in self.workers:
            thread.join(3)

    def close(self):
        if not self.closed:
            self.closed = True
            xbmcgui.WindowXML.close(self)

    def onInit(self):
        if self.ready:
            return
        self.ready = True
        self.setProperty('kids', '1' if db.KIDS else '')
        self.setProperty('show', '1' if self.show else '')
        self.setProperty('section', 'Episodes' if self.show else 'More Like This')
        self.describe()
        self.setProperty('status', 'Loading…' if self.show else '')
        self.spawn(self.load)
        self.spawn(common.watch_visibility, self)

    def describe(self):
        """Title, structured Netflix facts, synopsis, cast and artwork from what the tile knows, then TMDb."""
        li = self.li
        clean, tag, note = common.quality_of(self.name, li.getProperty('plot') if not self.show else '')
        self.setProperty('tag', tag or li.getProperty('tag') or '')
        self.setProperty('title', self.data.get('title') or clean)
        prov = meta_lib.provider_text(self.data)
        eyebrow_base = 'SERIES' if self.show else 'FILM'
        self.setProperty('eyebrow', '{0}  ·  {1}'.format(eyebrow_base, prov.upper()) if prov else eyebrow_base)
        rating_str = meta_lib.rating_text(self.data)
        length_str = meta_lib.length_text(self.data)
        genres_str = ', '.join(self.data.get('genres', [])[:3])
        lang_str = cat.title_case(self.group or '')
        facts = [rating_str, self.data.get('year', ''), length_str, genres_str, lang_str, prov, note]
        if not self.data:
            facts = [li.getProperty('meta')]
        plain_meta = ' · '.join(f for f in facts if f)
        self.setProperty('meta', plain_meta)
        self.setProperty('hero_meta', common.format_hero_meta(
            rating=rating_str,
            year=self.data.get('year', ''),
            length=length_str,
            genres=genres_str,
            lang=lang_str,
            providers=prov,
            tag=tag,
            fallback=li.getProperty('meta') or plain_meta,
        ))
        plot = li.getProperty('plot')
        if self.data.get('overview') and (not plot or '.' not in plot):
            plot = self.data['overview']
        self.setProperty('plot', plot or '')
        self.setProperty('cast', meta_lib.people_text(self.data) or li.getProperty('cast'))
        self.setProperty('fanart', self.data.get('backdrop') or li.getArt('fanart') or '')
        self.setProperty('poster', li.getArt('thumb') or self.data.get('poster') or '')
        self.labels()

    def labels(self):
        """Button labels and active-state properties for icons."""
        rating = db.rating(self.name)
        in_list = db.in_mylist(self.name)
        self.setProperty('listed', '1' if in_list else '')
        self.setProperty('liked', '1' if rating > 0 else '')
        self.setProperty('disliked', '1' if rating < 0 else '')
        self.setProperty('list_label', 'My List')
        self.setProperty('like_label', 'Liked' if rating > 0 else 'Like')
        self.setProperty('dislike_label', 'Disliked' if rating < 0 else 'Not for me')
        if self.show:
            if not self.getProperty('play_label'):
                self.setProperty('play_label', 'Play')
        else:
            position, duration, done = db.progress(db.play_key(common.item_of(self.li)))
            self.setProperty('play_label', 'Resume' if position > 30 and duration > 0 and not done else 'Play')

    # ---- loading ----

    def load(self):
        try:
            self.show_languages()
            token = self.version_token
            self.data = meta_lib.lookup(self.name, self.show, lang=self.group or '') or {}
            if self.closed or token != self.version_token:
                return
            common.apply_details(self.li, self.data)
            self.describe()
            if self.show:
                self.load_seasons()
            else:
                self.load_alike()
        except Exception:
            audit.error('title.load')
            self.setProperty('status', '')

    def show_languages(self):
        """Chips for each language this film is listed in. Telugu is selected when that copy exists."""
        try:
            current = {'item': common.item_of(self.li), 'parent': self.parent, 'group': self.group or ''}
            versions = discover.language_versions(self.name, self.show, current)
        except Exception:
            audit.error('title.languages')
            versions = []
        self.versions = versions
        if len(versions) < 2:
            return
        labels = [cat.title_case(entry.get('group') or 'Other') for entry in versions]
        telugu = next((n for n, entry in enumerate(versions) if db.lang_match(entry.get('group') or '', ['telugu'])), None)
        opened = next(
            (n for n, entry in enumerate(versions)
             if (entry['item'].get('url') or '') == (self.url or '')
             or ((entry.get('group') or '').lower() == (self.group or '').lower() and entry['item']['name'] == self.name)),
            0,
        )
        selected = telugu if telugu is not None else opened
        self.setProperty('langs', '1')
        with self.ui_lock:
            if self.closed:
                return
            chips = self.getControl(LANGS_ID)
            chips.reset()
            chips.addItems([xbmcgui.ListItem(label=label) for label in labels])
            chips.selectItem(selected)
        self.setProperty('language', labels[selected])
        if selected != opened:
            self.apply_version(selected)
        else:
            self.version_index = selected
        self.describe()

    def apply_version(self, index):
        entry = self.versions[index]
        item = entry['item']
        self.version_index = index
        self.name = item['name']
        self.group = entry.get('group') or None
        self.parent = entry.get('parent') or ''
        self.url = item.get('url') or ''
        self.show = item.get('t') == 'folder'
        self.li = common.list_item(item, self.parent, self.group)
        self.setProperty('show', '1' if self.show else '')
        self.setProperty('section', 'Episodes' if self.show else 'More Like This')
        self.setProperty('language', cat.title_case(self.group or 'Other'))

    def use_version(self, index):
        if self.closed or not (0 <= index < len(self.versions)) or index == self.version_index:
            return
        self.version_token += 1
        token = self.version_token
        self.apply_version(index)
        self.data = {}
        self.describe()
        self.setProperty('status', 'Loading…' if self.show else '')
        try:
            data = meta_lib.lookup(self.name, self.show, lang=self.group or '') or {}
        except Exception:
            audit.error('title.version')
            data = {}
        if self.closed or token != self.version_token:
            return
        self.data = data
        common.apply_details(self.li, self.data)
        self.describe()
        self.labels()
        if self.show:
            self.load_seasons()
        else:
            self.seasons = []
            self.episode_items = []
            self.load_alike()

    def load_alike(self):
        token = self.version_token
        alike = discover.similar_entries(self.name, False, self.group or '', 24)
        if self.closed or token != self.version_token:
            return
        items = [common.entry_item(e, meta=e.get('reason') or cat.title_case(e.get('group') or '')) for e in alike]
        with self.ui_lock:
            if self.closed or token != self.version_token:
                return
            self.getControl(ALIKE_ID).reset()
            if items:
                self.getControl(ALIKE_ID).addItems(items)
            else:
                self.setProperty('section', '')
        if items:
            common.enrich(self.getControl(ALIKE_ID), lambda: not self.closed, 12, self.ui_lock)

    def load_seasons(self):
        token = self.version_token
        try:
            raw = cat.get_dir(self.url)
        except Exception as e:
            self.setProperty('status', 'Could not load: {0}'.format(e))
            return
        if self.closed or token != self.version_token:
            return
        shown = cat.showable(raw)
        folders = [f for f in shown if f['t'] == 'folder']
        plays = [i for i in shown if i['t'] == 'play']
        seen_urls = {self.url}
        nxt = next((i['url'] for i in raw if i['t'] == 'next'), None)
        if folders and not plays:
            for _ in range(3):
                if not nxt or nxt in seen_urls or self.closed:
                    break
                seen_urls.add(nxt)
                try:
                    more = cat.get_dir(nxt)
                except Exception:
                    break
                folders += [f for f in cat.showable(more) if f['t'] == 'folder' and f['url'] not in {x['url'] for x in folders}]
                nxt = next((i['url'] for i in more if i['t'] == 'next'), None)
        if self.closed:
            return
        if folders and not plays and sum(1 for f in folders if SEASON_LIKE.search(f['name'])) < (len(folders) + 1) // 2:
            self.fallback = True
            self.close()
            return
        if not folders:
            self.seasons = [('Episodes', self.url)]
        else:
            nums = [episodes.season_number(f['name']) for f in folders]
            year_folders = bool(nums) and all(1900 <= n <= 2100 for n in nums) and not any(
                re.search(r'\b(season|series|part|vol|chapter)\b', f['name'], re.I) for f in folders
            )
            positive = [n for n in nums if 0 < n < 1900]
            ongoing_high = bool(positive) and min(positive) > 1 and len(folders) > 1
            folders.sort(key=lambda f: episodes.season_number(f['name']), reverse=(year_folders or ongoing_high))
            self.seasons = [(cat.title_case(f['name']), f['url']) for f in folders]
            if plays:
                self.seasons.insert(0, ('Episodes', self.url))
        last = (db.meta('last:' + self.name) or {}).get('season')
        chosen = next((n for n, (label, _) in enumerate(self.seasons) if label.lower() == (last or '').lower()), 0)
        with self.ui_lock:
            if self.closed or token != self.version_token:
                return
            chips = self.getControl(SEASONS_ID)
            chips.reset()
            chips.addItems([xbmcgui.ListItem(label=label) for label, _ in self.seasons])
            chips.selectItem(chosen)
        self.show_season(chosen, auto_fallback=True)

    def show_season(self, index, auto_fallback=False):
        label, url = self.seasons[index]
        version = self.version_token
        self.season = label
        self.setProperty('season', label)
        self.loading += 1
        token = self.loading
        self.next_episodes_url = None
        self.episode_urls = set()
        self.seen_episode_keys = set()
        self.known_episodes = {}
        self.loading_more = False
        self.setProperty('status', 'Loading {0}…'.format(label))
        self.load_episodes_page(url, label, token, version=version, first_page=True)
        if (auto_fallback and not self.episode_items and len(self.seasons) > 1
                and not self.closed and token == self.loading and version == self.version_token):
            for alt in range(len(self.seasons)):
                if alt == index:
                    continue
                alt_label, alt_url = self.seasons[alt]
                self.season = alt_label
                self.setProperty('season', alt_label)
                self.next_episodes_url = None
                self.episode_urls = set()
                self.seen_episode_keys = set()
                self.known_episodes = {}
                self.setProperty('status', 'Loading {0}…'.format(alt_label))
                self.load_episodes_page(alt_url, alt_label, token, version=version, first_page=True)
                if self.closed or token != self.loading or version != self.version_token:
                    return
                if self.episode_items:
                    with self.ui_lock:
                        if not self.closed and token == self.loading and version == self.version_token:
                            self.getControl(SEASONS_ID).selectItem(alt)
                    return

    def load_episodes_page(self, url, label, token, version=None, first_page=False):
        if version is None:
            version = self.version_token
        if not url or url in self.episode_urls:
            return
        self.episode_urls.add(url)
        if not first_page:
            self.setProperty('status', 'Loading more episodes…')
        try:
            raw = cat.get_dir(url)
        except Exception as e:
            if first_page:
                self.setProperty('status', 'Could not load: {0}'.format(e))
            else:
                self.episode_urls.discard(url)
                self.next_episodes_url = url
                self.setProperty('status', '')
            return
        if self.closed or token != self.loading or version != self.version_token:
            return
        nxt = next((i['url'] for i in raw if i['t'] == 'next'), None)
        self.next_episodes_url = nxt if nxt and nxt not in self.episode_urls else None
        shown = cat.showable(raw)
        found = [i for i in shown if i['t'] == 'play']
        if first_page and not found:
            subfolders = [i for i in shown if i['t'] == 'folder']
            if subfolders:
                items = []
                for n, sub in enumerate(subfolders):
                    li = common.list_item(sub, url, self.group or self.name, meta='Open folder', label=cat.title_case(sub['name']))
                    li.setProperty('t', 'subfolder')
                    li.setProperty('number', str(n + 1))
                    li.setProperty('season', label)
                    li.setProperty('plot', sub.get('plot') or self.getProperty('plot'))
                    if not li.getArt('thumb') and self.getProperty('fanart'):
                        li.setArt({'thumb': self.getProperty('fanart')})
                    items.append(li)
                with self.ui_lock:
                    if self.closed or token != self.loading or version != self.version_token:
                        return
                    row = self.getControl(EPISODES_ID)
                    row.reset()
                    row.addItems(items)
                    row.selectItem(0)
                    self.episode_items = items
                self.setProperty('status', '')
                self.setProperty('play_label', 'Open')
                return

        deduped = []
        for i in found:
            key = db.play_key(i)
            if key not in self.seen_episode_keys:
                self.seen_episode_keys.add(key)
                deduped.append(i)
        found = deduped
        reversed_order = False
        if first_page and not self.next_episodes_url:
            reversed_order = len(found) > 10
            found.sort(key=lambda i: cat.natural_key(i['name']), reverse=reversed_order)
        if first_page and found:
            try:
                self.known_episodes = episodes.names(self.name, label, self.group or '', self.data)
            except Exception as e:
                cat.log('episode names failed: {0}'.format(e))
                self.known_episodes = {}
        if self.closed or token != self.loading or version != self.version_token:
            return
        known = self.known_episodes
        marks = db.progress_for([db.play_key(i) for i in found])
        last = db.last_played([db.play_key(i) for i in found]) if first_page else None
        base_index = 0 if first_page else len(self.episode_items)
        items, upnext = [], None
        for n, i in enumerate(found):
            number = episodes.episode_number(i['name']) or (base_index + n + 1)
            info = known.get(number) or {}
            position, duration, done = marks.get(db.play_key(i), (0, 0, False))
            percent = int(100 * position / duration) if (duration and position > 30 and not done) else 0
            li = common.list_item(
                i, url, self.group or self.name, meta='',
                label=episode_label(i['name'], number, info),
                series=self.name, progress=max(1, percent) if percent else 0,
            )
            li.setProperty('number', str(number))
            li.setProperty('season', label)
            li.setProperty('done', '1' if done else '')
            li.setProperty('plot', info.get('plot') or (i.get('plot') if '.' in (i.get('plot') or '') else '') or self.getProperty('plot'))
            if info.get('runtime'):
                li.setProperty('length', '{0}m'.format(int(info['runtime'])))
            note = 'Watched' if done else ('Resume from ' + common.clock(position) if position > 30 else '')
            li.setProperty('meta', ' · '.join(x for x in (li.getProperty('length'), note) if x))
            if info.get('still'):
                li.setArt({'thumb': info['still']})
            elif not li.getArt('thumb') and self.getProperty('fanart'):
                li.setArt({'thumb': self.getProperty('fanart')})
            if self.getProperty('fanart'):
                li.setArt({'fanart': self.getProperty('fanart')})
            if first_page and last and db.play_key(i) == last[0]:
                if not last[1]:
                    upnext = n
                else:
                    upnext = max(0, n - 1) if reversed_order else min(n + 1, len(found) - 1)
            items.append(li)
        if first_page and upnext is None:
            upnext = next((n for n, i in enumerate(found) if not marks.get(db.play_key(i), (0, 0, False))[2]), 0)
        with self.ui_lock:
            if self.closed or token != self.loading or version != self.version_token:
                return
            row = self.getControl(EPISODES_ID)
            if first_page:
                row.reset()
                row.addItems(items)
                if items:
                    row.selectItem(upnext)
                self.episode_items = items
            elif items:
                position = row.getSelectedPosition()
                row.addItems(items)
                if position >= 0:
                    row.selectItem(position)
                self.episode_items += items
        if not self.episode_items:
            self.setProperty('status', 'No episodes found')
        elif self.next_episodes_url:
            self.setProperty('status', '{0}+ episodes · scroll right for more'.format(len(self.episode_items)))
        else:
            self.setProperty('status', '')
        if first_page and items:
            self.setProperty(
                'play_label',
                '{0} E{1}'.format('Resume' if items[upnext].getProperty('progress') else 'Play', items[upnext].getProperty('number')),
            )

    def load_more_episodes(self, token):
        if self.loading_more or not self.next_episodes_url or self.closed or token != self.loading:
            return
        self.loading_more = True
        url, self.next_episodes_url = self.next_episodes_url, None
        try:
            self.load_episodes_page(url, self.season, token, first_page=False)
        finally:
            self.loading_more = False

    def refresh(self):
        if self.closed:
            return
        self.labels()
        if self.show and self.seasons:
            index = next((n for n, (label, _) in enumerate(self.seasons) if label == self.season), 0)
            self.show_season(index)

    # ---- actions ----

    def open_episode_item(self, li):
        import grid_page
        if li.getProperty('t') == 'subfolder':
            sub_name = li.getProperty('name') or li.getLabel()
            trail = (self.name, self.season, sub_name) if self.season and self.season != 'Episodes' else (self.name, sub_name)
            if grid_page.open_grid(sub_name, url=li.getProperty('url'), group=self.group, trail=trail, plot=self.getProperty('plot')):
                self.close()
            return
        self.play(li)

    def play(self, li):
        player.start(li)
        if player.PLAYER.isPlaying():
            self.spawn(self.after_playback, li)

    def after_playback(self, li):
        if li.getProperty('series'):
            player.autoplay_after(li, self)
        else:
            player.follow_until_done(self)
        self.refresh()

    def play_pressed(self):
        if self.show:
            if not self.episode_items:
                return
            row = self.getControl(EPISODES_ID)
            self.open_episode_item(self.episode_items[max(0, row.getSelectedPosition())])
        else:
            self.play(self.li)

    @common.exclusive
    def onClick(self, control_id):
        if control_id == common.BACK_ID:
            if not player.stop_if_playing_behind():
                self.close()
        elif control_id == PLAY_B:
            self.play_pressed()
        elif control_id == TRAILER_B:
            player.watch_trailer(self.li)
        elif control_id == LIST_B:
            item, parent, group = common.item_of(self.li), self.parent, self.group
            added = db.toggle_mylist(item, parent, group)
            db.log_event('listed' if added else 'unlisted', item['name'], group, cat.section_of(parent)[0])
            common.notify(('Added to' if added else 'Removed from') + ' My List', 2000)
            self.labels()
        elif control_id in (LIKE_B, DISLIKE_B):
            item, parent, group = common.item_of(self.li), self.parent, self.group
            value = 1 if control_id == LIKE_B else -1
            if db.rating(self.name) == value:
                value = 0
            db.rate(item, parent, group, value)
            db.log_event('liked' if value > 0 else 'disliked' if value < 0 else 'unrated', item['name'], group, cat.section_of(parent)[0])
            db.set_meta('recs_dirty', True)
            recs.mark_dirty()
            self.labels()
        elif control_id == LANGS_ID:
            index = self.getControl(LANGS_ID).getSelectedPosition()
            if 0 <= index < len(self.versions) and index != self.version_index:
                audit.event('lang_switch', title=self.name[:80], to_lang=self.versions[index].get('group') or '')
                self.spawn(self.use_version, index)
            else:
                self.setFocusId(SEASONS_ID if self.show else ALIKE_ID)
        elif control_id == SEASONS_ID:
            index = self.getControl(SEASONS_ID).getSelectedPosition()
            if 0 <= index < len(self.seasons) and self.seasons[index][0] != self.season:
                self.spawn(self.show_season, index)
            else:
                self.setFocusId(EPISODES_ID)
        elif control_id == EPISODES_ID:
            row = self.getControl(EPISODES_ID)
            index = row.getSelectedPosition()
            if 0 <= index < len(self.episode_items):
                self.open_episode_item(self.episode_items[index])
        elif control_id == ALIKE_ID:
            li = self.getControl(ALIKE_ID).getSelectedItem()
            if li is not None and common.is_title(li):
                if open_title(li):
                    self.close()

    def onAction(self, action):
        import grid_page
        if self.closed or common.BUSY['on']:
            return
        code = action.getId()
        if code in common.ACTION_BACK:
            if not player.stop_if_playing_behind():
                self.close()
            return
        focus = self.getFocusId()
        if focus == LANGS_ID and code in (common.ACTION_LEFT, common.ACTION_RIGHT):
            index = self.getControl(LANGS_ID).getSelectedPosition()
            if 0 <= index < len(self.versions) and index != self.version_index:
                self.spawn(self.use_version, index)
        elif focus == SEASONS_ID and code in (common.ACTION_LEFT, common.ACTION_RIGHT):
            index = self.getControl(SEASONS_ID).getSelectedPosition()
            if 0 <= index < len(self.seasons) and self.seasons[index][0] != self.season:
                self.spawn(self.show_season, index)
        elif code == common.ACTION_CONTEXT or (common.TOUCH and code == common.ACTION_RIGHT_CLICK):
            common.BUSY['on'] = True
            try:
                target = self.li
                if focus == ALIKE_ID:
                    target = self.getControl(ALIKE_ID).getSelectedItem() or self.li
                elif focus == EPISODES_ID and self.episode_items:
                    target = self.episode_items[max(0, self.getControl(EPISODES_ID).getSelectedPosition())]
                result = dialogs.context_menu(target, True, open_title, grid_page.open_grid, activate)
            finally:
                common.BUSY['on'] = False
            if result == 'home':
                common.NAV['home'] = True
                self.close()
            elif result == 'changed' or target is self.li:
                self.labels()
        elif code == common.ACTION_INFO:
            common.BUSY['on'] = True
            try:
                player.watch_trailer(self.li)
            finally:
                common.BUSY['on'] = False
        elif focus == EPISODES_ID and self.next_episodes_url and not self.loading_more:
            row = self.getControl(EPISODES_ID)
            if row.getSelectedPosition() >= len(self.episode_items) - 6:
                self.spawn(self.load_more_episodes, self.loading)
