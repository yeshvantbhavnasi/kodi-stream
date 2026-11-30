# Modern Netflix / Apple TV-style in-app Search overlay with compact 6x6 keyboard, Voice Mode QR bridge,
# and instant live-as-you-type poster results.
import re
import threading
import time

import xbmcgui

import catalogue as cat
import common
import db
import library
import meta as meta_lib
import recs
import voice

SEARCH_KEYS = list('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')


def open_search(prompt='Search movies, shows, or channels', initial='', kinds=None, youtube_mode=False):
    """Open the modern in-app Search overlay.
    Returns ('query', text), ('item', ListItem), or (None, None) if cancelled."""
    win = SearchDialog(common.skin('search'), common.ADDON_PATH, 'Default', '1080i')
    win.setup(prompt, initial=initial, kinds=kinds, youtube_mode=youtube_mode)
    was_busy, common.BUSY['on'] = common.BUSY['on'], False
    common.OPEN['grids'] += 1
    try:
        win.doModal()
    finally:
        win.stop()
        common.BUSY['on'] = was_busy
        common.OPEN['grids'] -= 1
    result = win.result
    del win
    return result


class SearchDialog(xbmcgui.WindowXMLDialog):
    VOICE_BTN, GO_BTN, CLOSE_BTN = 501, 502, 503
    SPACE_BTN, BKSP_BTN, CLEAR_BTN = 510, 511, 512
    KEYS_ID, RECENT_ID, RES_ID = 520, 530, 540

    def setup(self, prompt, initial='', kinds=None, youtube_mode=False):
        self.prompt = prompt
        self.query = (initial or '').strip()
        self.kinds = kinds
        self.youtube_mode = youtube_mode
        self.result = (None, None)
        self.closed = False
        self.search_seq = 0
        self.voice_active = False
        self.voice_code = None
        self.voice_seq = 0
        self.last_entries = []

    def stop(self):
        self.closed = True
        self.voice_active = False

    def onInit(self):
        self.setProperty('placeholder', self.prompt)
        self.setProperty('voice_label', 'Voice')
        self.setProperty('voice_active', '')
        self.setProperty('query', self.query)
        keys = self.getControl(self.KEYS_ID)
        keys.reset()
        keys.addItems([xbmcgui.ListItem(ch) for ch in SEARCH_KEYS])
        self._load_recent()
        self._trigger_live_search(immediate=True)
        self.setFocusId(self.KEYS_ID)

    def _load_recent(self):
        seen, recent = set(), []
        try:
            for ev in reversed(db.events(100)):
                if ev.get('action') == 'searched':
                    q = (ev.get('name') or '').strip()
                    if q and q.lower() not in seen:
                        seen.add(q.lower())
                        recent.append(q)
                        if len(recent) >= 5:
                            break
        except Exception:
            pass
        ctrl = self.getControl(self.RECENT_ID)
        ctrl.reset()
        if recent:
            ctrl.addItems([xbmcgui.ListItem(q) for q in recent])
            self.setProperty('has_recent', '1')
        else:
            self.setProperty('has_recent', '')

    def _set_query(self, text, immediate=False):
        self.query = text
        self.setProperty('query', self.query)
        self._trigger_live_search(immediate=immediate)

    def _trigger_live_search(self, immediate=False):
        self.search_seq += 1
        seq = self.search_seq
        q = self.query.strip()
        if self.youtube_mode:
            self.setProperty('results_heading', 'YouTube Search' if not q else 'YouTube · “{0}”'.format(q))
            self.setProperty('results_empty', 'Press Search (or use Voice) to search YouTube for “{0}”'.format(q) if q else 'Type or use Voice Mode to search YouTube')
            try:
                self.getControl(self.RES_ID).reset()
            except Exception:
                pass
            return

        def worker():
            if not immediate:
                time.sleep(0.16)
            if self.closed or seq != self.search_seq:
                return
            entries = []
            if not q:
                seen = set()
                try:
                    for row in (recs.STATE.get('rows') or []):
                        row_entries = row[1] if isinstance(row, tuple) else (row.get('entries') or [])
                        for e in row_entries:
                            it = e.get('item') or {}
                            if self.kinds and e.get('kind') and e.get('kind') not in self.kinds:
                                continue
                            clean = (common.quality_of(it.get('name') or '')[0] or it.get('name') or '').strip().lower()
                            if clean and clean not in seen and it.get('img') and not cat.GENERIC_IMG.search(it.get('img')):
                                seen.add(clean)
                                entries.append(e)
                                if len(entries) >= 20:
                                    break
                        if len(entries) >= 20:
                            break
                except Exception:
                    pass
                heading = 'Popular & Recommended' if entries else 'Type or tap Voice to search'
                empty_msg = '' if entries else 'Use the keyboard or tap Voice to speak in English, Telugu, or Hindi'
            else:
                try:
                    saved = [] if db.KIDS else library.search(q, kinds=self.kinds, limit=60)
                except Exception:
                    saved = []
                try:
                    local = [dict(h, meta=cat.title_case(h.get('group') or '')) for h in db.find_names(q, 30)
                             if not self.kinds or not h.get('kind') or h.get('kind') in self.kinds]
                    local = db.only_chosen(local, lambda e: e.get('group')) if local else []
                except Exception:
                    local = []
                by_title = {}
                order = []
                for e in list(saved) + list(local):
                    it = e.get('item') or {}
                    raw_name = it.get('name') or ''
                    if not raw_name:
                        continue
                    clean = (common.quality_of(raw_name)[0] or raw_name).strip()
                    key = clean.lower()
                    has_img = bool(it.get('img') and not cat.GENERIC_IMG.search(it.get('img')))
                    is_teaser = bool(re.search(r'\b(teaser|trailer|promo|glimpse)\b', raw_name, re.I))
                    rank = (1 if is_teaser else 0, 0 if has_img else 1)
                    if key not in by_title:
                        by_title[key] = (rank, e)
                        order.append(key)
                    elif rank < by_title[key][0]:
                        by_title[key] = (rank, e)
                ranked = [by_title[k] for k in order]
                ranked.sort(key=lambda pair: pair[0])
                entries = [pair[1] for pair in ranked]
                heading = 'Instant Results ({0})'.format(len(entries)) if entries else 'No instant matches yet'
                empty_msg = '' if entries else 'Press Search to check full Sasta TV catalogue for “{0}”'.format(q)
            if self.closed or seq != self.search_seq:
                return
            self.last_entries = entries[:25]
            tiles = []
            for e in self.last_entries:
                li = common.entry_item(e, meta=e.get('meta'))
                try:
                    is_show = (e.get('kind') in ('TV Shows', 'Web Series', 'English TV')) or (e.get('item', {}).get('t') == 'folder')
                    info = meta_lib.lookup(li.getLabel(), show=is_show, fetch=False)
                    if info:
                        if info.get('poster'):
                            li.setArt({'thumb': info['poster']})
                            li.setProperty('wide', '')
                        common.apply_details(li, info)
                except Exception:
                    pass
                tiles.append(li)
            try:
                self.setProperty('results_heading', heading)
                self.setProperty('results_empty', empty_msg)
                ctrl = self.getControl(self.RES_ID)
                ctrl.reset()
                if tiles:
                    ctrl.addItems(tiles)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_voice(self):
        if self.voice_active:
            self._stop_voice()
            return
        self.voice_active = True
        self.voice_code = None
        self.voice_seq = 0
        self.setProperty('voice_active', '1')
        self.setProperty('voice_label', 'Listening…')
        self.setProperty('voice_qr', '')
        self.setProperty('voice_short_url', 'Connecting…')
        self.setProperty('voice_status', 'Starting secure voice session…')

        def voice_worker():
            try:
                code, url, qr_path = voice.start_session()
            except Exception as exc:
                if not self.closed and self.voice_active:
                    self.setProperty('voice_short_url', 'Voice unavailable')
                    self.setProperty('voice_status', str(exc)[:100])
                return
            if self.closed or not self.voice_active:
                return
            self.voice_code = code
            short = url.replace('https://', '').replace('http://', '')
            self.setProperty('voice_qr', qr_path)
            self.setProperty('voice_short_url', short)
            self.setProperty('voice_status', 'Tap the mic on your phone and speak in English, Telugu, or Hindi')
            while not self.closed and self.voice_active and self.voice_code == code:
                time.sleep(0.6)
                try:
                    data = voice.poll_session(code)
                except Exception:
                    data = None
                if not data or self.closed or not self.voice_active:
                    continue
                seq = data.get('seq') or 0
                if seq > self.voice_seq:
                    self.voice_seq = seq
                    text = (data.get('text') or '').strip()
                    if text:
                        self._set_query(text, immediate=True)
                    if data.get('final') and text:
                        self._stop_voice()
                        try:
                            if self.last_entries and not self.youtube_mode:
                                self.setFocusId(self.RES_ID)
                            else:
                                self.setFocusId(self.GO_BTN)
                        except Exception:
                            pass
                        return

        threading.Thread(target=voice_worker, daemon=True).start()

    def _stop_voice(self):
        self.voice_active = False
        self.voice_code = None
        self.setProperty('voice_active', '')
        self.setProperty('voice_label', 'Voice')

    def onClick(self, control_id):
        if control_id == self.CLOSE_BTN:
            self.close()
        elif control_id == self.VOICE_BTN:
            self._toggle_voice()
        elif control_id == self.GO_BTN:
            if self.query.strip():
                self.result = ('query', self.query.strip())
                self.close()
            else:
                common.notify('Type or speak a title first')
        elif control_id == self.SPACE_BTN:
            if self.query and not self.query.endswith(' '):
                self._set_query(self.query + ' ')
        elif control_id == self.BKSP_BTN:
            if self.query:
                self._set_query(self.query[:-1])
        elif control_id == self.CLEAR_BTN:
            self._set_query('')
        elif control_id == self.KEYS_ID:
            li = self.getControl(self.KEYS_ID).getSelectedItem()
            if li:
                ch = li.getLabel()
                self._set_query(self.query + (ch if not self.query or self.query.endswith(' ') else ch.lower()))
        elif control_id == self.RECENT_ID:
            li = self.getControl(self.RECENT_ID).getSelectedItem()
            if li:
                self.result = ('query', li.getLabel().strip())
                self.close()
        elif control_id == self.RES_ID:
            li = self.getControl(self.RES_ID).getSelectedItem()
            if li:
                self.result = ('item', li)
                self.close()

    def onAction(self, action):
        aid = action.getId()
        if aid in common.ACTION_BACK:
            if self.voice_active:
                self._stop_voice()
                self.setFocusId(self.KEYS_ID)
                return
            self.close()
            return
        if aid == 110:  # ACTION_BACKSPACE
            if self.query:
                self._set_query(self.query[:-1])
            return
        code = action.getButtonCode() & 0xFF
        if 32 <= code <= 126 and aid == 0:
            self._set_query(self.query + chr(code))
