# Modern event-driven playback engine: StreamPlayer (onAVStarted verified resume & preferred audio selection),
# cinematic Netflix-style LoadingOverlay, unified NextUp card, trailers, and offline downloads playback.
import math
import os
import threading
import time
from urllib.parse import parse_qsl

import xbmc
import xbmcgui

import audit
import catalogue as cat
import common
import db
import downloads as dl
import meta as meta_lib
import youtube as yt

NEXT_IN = 10        # seconds the next episode waits before starting automatically
NEXT_AT = 60        # seconds before an episode ends when the Next Episode card appears
START_TIMEOUT = 45  # seconds to wait for the provider addon to deliver a stream

# Tracks active/recent stream state so Back can cancel an in-flight stream cleanly.
PLAY = {'since': 0.0, 'cancel': False, 'stopper': False, 'ended': ''}

# Language tokens matched against Kodi's Player.getAvailableAudioStreams() codes and track names.
AUDIO_TOKENS = {
    'telugu': ('tel', 'te', 'telugu'),
    'hindi': ('hin', 'hi', 'hindi'),
    'tamil': ('tam', 'ta', 'tamil'),
    'malayalam': ('mal', 'ml', 'malayalam'),
    'kannada': ('kan', 'kn', 'kannada'),
    'english': ('eng', 'en', 'english'),
    'marathi': ('mar', 'mr', 'marathi'),
    'bengali': ('ben', 'bn', 'bengali', 'bangla'),
    'punjabi': ('pan', 'pa', 'punjabi'),
    'gujarati': ('guj', 'gu', 'gujarati'),
    'urdu': ('urd', 'ur', 'urdu'),
}


class StreamPlayer(xbmc.Player):
    """Persistent xbmc.Player subclass that reacts immediately to AV start, errors, and natural end."""

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()
        self.av_started = threading.Event()
        self.playback_started = threading.Event()
        self.error_seen = threading.Event()
        self.session_id = 0
        self.resume_target = 0
        self.preferred_lang = ''
        self.is_live = False

    def prepare(self, resume=0, lang='', live=False):
        with self._lock:
            self.session_id += 1
            sid = self.session_id
            self.resume_target = resume if not live else 0
            self.preferred_lang = (lang or '').strip().lower()
            self.is_live = bool(live)
            self.av_started.clear()
            self.playback_started.clear()
            self.error_seen.clear()
            PLAY['ended'] = ''
            return sid

    def onPlayBackStarted(self):
        self.playback_started.set()

    def onAVStarted(self):
        self.av_started.set()
        with self._lock:
            sid = self.session_id
            resume = self.resume_target
            lang = self.preferred_lang
            live = self.is_live
        threading.Thread(target=self._configure_stream, args=(sid, resume, lang, live), daemon=True).start()

    def onPlayBackEnded(self):
        if not PLAY['cancel']:
            PLAY['ended'] = 'natural'

    def onPlayBackError(self):
        self.error_seen.set()
        if not PLAY['cancel']:
            PLAY['ended'] = 'broken'

    def onPlayBackStopped(self):
        if not PLAY['ended']:
            PLAY['ended'] = 'user' if PLAY['cancel'] else 'stopped'

    def _configure_stream(self, sid, resume, lang, live):
        """Once AV frames flow: select the viewer's preferred audio track (Telugu first) and verify resume seek."""
        monitor = xbmc.Monitor()
        if live or PLAY['cancel'] or sid != self.session_id:
            return
        # 1. Preferred audio track selection on multi-audio MKV/HLS streams.
        try:
            streams = self.getAvailableAudioStreams() or []
            if len(streams) > 1:
                order = []
                if lang and lang not in ('youtube', 'sports', 'kids', 'other'):
                    order.append(lang)
                for g in cat.top_groups():
                    if g not in order:
                        order.append(g)
                chosen_idx = None
                for wanted in order:
                    tokens = AUDIO_TOKENS.get(wanted, (wanted,))
                    for idx, raw_stream in enumerate(streams):
                        low = (raw_stream or '').strip().lower()
                        parts = [p.strip() for p in low.replace('(', ' ').replace(')', ' ').replace('-', ' ').split()]
                        if low in tokens or any(tok in parts for tok in tokens) or any(len(tok) > 3 and tok in low for tok in tokens):
                            chosen_idx = idx
                            break
                    if chosen_idx is not None:
                        break
                if chosen_idx is not None:
                    self.setAudioStream(chosen_idx)
        except Exception as e:
            cat.log('audio track select skipped: {0}'.format(e))

        # 2. Verified resume seek once demuxer duration is ready.
        if resume > 30 and not PLAY['cancel'] and sid == self.session_id:
            for _ in range(35):
                if PLAY['cancel'] or sid != self.session_id or not self.isPlayingVideo():
                    return
                try:
                    if self.getTotalTime() > 0:
                        break
                except Exception:
                    pass
                if monitor.waitForAbort(0.1):
                    return
            try:
                self.seekTime(float(resume))
            except Exception:
                return
            if monitor.waitForAbort(0.45):
                return
            if not PLAY['cancel'] and sid == self.session_id and self.isPlayingVideo():
                try:
                    if self.getTotalTime() > resume + 10 and self.getTime() < resume - 15:
                        self.seekTime(float(resume))
                except Exception:
                    pass


PLAYER = StreamPlayer()


class LoadingOverlay(xbmcgui.WindowXMLDialog):
    """Cinematic Netflix-style pre-play overlay replacing Kodi's stock DialogProgress.
    Immune to held-OK remote repeats; only Back (or tapping Cancel on touch) cancels."""

    CANCEL_BTN = 701
    BAR_CTRL = 702

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cancelled = False

    def onClick(self, control_id):
        if control_id == self.CANCEL_BTN:
            self.cancelled = True

    def onAction(self, action):
        if action.getId() in common.ACTION_BACK:
            self.cancelled = True


def _open_loading(eyebrow, title, subtitle='', phase='Connecting to stream…', fanart='', poster='', is_yt=False):
    dlg = LoadingOverlay(common.skin('loading'), common.ADDON_PATH, 'Default', '1080i')
    dlg.setProperty('eyebrow', eyebrow)
    dlg.setProperty('title', title)
    dlg.setProperty('subtitle', subtitle)
    dlg.setProperty('phase', phase)
    dlg.setProperty('fanart', fanart or '')
    dlg.setProperty('poster', poster or '')
    dlg.setProperty('youtube', '1' if is_yt else '')
    dlg.show()
    return dlg


def _animate_loading_bar(dlg, tick):
    """Glide the crimson shimmer bar smoothly across the 520px loading track."""
    try:
        bar = dlg.getControl(LoadingOverlay.BAR_CTRL)
        # Smooth sinusoidal sweep across x = 60 .. 420 (track width 520, bar width 160)
        wave = 0.5 * (1.0 - math.cos(tick * 0.22))
        bar.setPosition(60 + int(round(wave * 360)), 564)
    except Exception:
        pass


def follow(key, name, group, kind, live, session_id=None):
    """While a title plays: save progress every 5s, and stop cleanly if the viewer backs out of fullscreen video."""
    monitor = xbmc.Monitor()
    position = duration = 0
    seen_fullscreen, away, tick = False, 0, 0
    for _ in range(40):
        if PLAYER.isPlayingVideo() or PLAY['cancel'] or monitor.waitForAbort(0.25):
            break
    while PLAYER.isPlayingVideo():
        if session_id is not None and session_id != PLAYER.session_id:
            return  # another stream was launched intentionally
        if PLAY['cancel']:
            PLAY['ended'] = 'user'
            PLAYER.stop()
            break
        if xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)'):
            seen_fullscreen, away = True, 0
            PLAY['since'] = 0
        else:
            # Give newly started streams up to 10s to enter fullscreenvideo; once fullscreen was seen, stop quickly on Back.
            away += 1
            if away >= (2 if seen_fullscreen else 10):
                PLAY['ended'] = 'user'
                PLAYER.stop()
                break
        if not live and key and tick % 5 == 0:
            try:
                position, duration = PLAYER.getTime(), PLAYER.getTotalTime()
                if duration > 0:
                    db.update_progress(key, position, duration)
            except Exception:
                break
        tick += 1
        if monitor.waitForAbort(1):
            return
    if not PLAY['ended'] or PLAY['ended'] == 'stopped':
        still_full = xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)')
        if duration <= 0 or position >= duration * 0.85:
            PLAY['ended'] = 'natural'
        elif still_full or (duration > 180 and 0 < position < 25 and PLAYER.error_seen.is_set()):
            PLAY['ended'] = 'broken'
        elif not PLAY['ended']:
            PLAY['ended'] = 'stopped'
    audit.event('play_ended', title=name, position=int(position), duration=int(duration), ended=PLAY['ended'])
    home = common.HOME['window']
    if home is not None and not home.closed and home.tab == 'home' and not live:
        home.load_tab('home')
    if not live and key and duration > 0:
        percent = int(100 * position / duration)
        db.log_event('finished' if percent >= 90 else 'stopped', name, group, kind, 'watched {0}%'.format(percent))


def stop_if_playing_behind():
    """Back on a menu while a stream is starting or playing behind it: stop the stream instead of navigating."""
    if xbmc.getCondVisibility('Window.IsActive(fullscreenvideo)'):
        return False
    starting = PLAY['since'] and time.time() - PLAY['since'] < 30
    if not (starting or PLAYER.isPlayingVideo()):
        return False
    PLAY['cancel'] = True
    PLAY['since'] = 0
    if PLAYER.isPlaying():
        PLAYER.stop()
    threading.Thread(target=stop_late_arrival, daemon=True).start()
    common.notify('Stopped')
    return True


def stop_late_arrival():
    """After a cancel, stop the stream if the provider delivers it late. Only one of these runs at a time."""
    if PLAY['stopper']:
        return
    PLAY['stopper'] = True
    monitor = xbmc.Monitor()
    try:
        quiet = 0
        for _ in range(40):
            if not PLAY['cancel']:
                return
            if PLAYER.isPlaying():
                PLAYER.stop()
                quiet = 0
            else:
                quiet += 1
                if quiet >= 12:
                    return
            if monitor.waitForAbort(1):
                return
    finally:
        PLAY['stopper'] = False
        PLAY['cancel'] = False


def _backdrop_and_poster(li, series=None, show=False):
    fanart = li.getArt('fanart') or ''
    poster = li.getArt('thumb') or ''
    if not fanart and meta_lib.enabled():
        lookup_name = series or li.getProperty('name') or li.getLabel()
        cached = meta_lib.lookup(lookup_name, bool(series or show), fetch=False, lang=li.getProperty('group') or '')
        if cached:
            fanart = cached.get('backdrop') or fanart
            poster = poster or cached.get('poster') or ''
    return fanart, poster


def start(li, restart=False):
    """Launch a movie, episode, live channel, or YouTube video with the cinematic Netflix loading screen."""
    item = common.item_of(li)
    parent, group = li.getProperty('parent'), li.getProperty('group') or None
    series = li.getProperty('series') or None
    clean_title = common.quality_of(series or item['name'])[0] or (series or item['name'])
    label = '{0} · {1}'.format(series, item['name']) if series else item['name']
    live = cat.is_live(item)
    is_yt = yt.is_youtube(item.get('url'))

    # Saved entries (history, My List, suggestions) can hold an expired live link; refresh it first.
    if li.getProperty('saved') and live and parent:
        try:
            item = next((i for i in cat.get_dir(parent, fresh=True) if i['name'] == item['name'] and i['t'] == 'play'), item)
        except Exception:
            pass
    if is_yt and not yt.ensure_installed('play this video'):
        return

    key = db.play_key(item)
    position, duration, done = db.progress(key)
    resume = position if (not live and not restart and not done and position > 30 and duration > 0) else 0
    monitor = xbmc.Monitor()
    if PLAYER.isPlaying():
        PLAYER.stop()
        monitor.waitForAbort(0.4)

    if series and li.getProperty('season'):
        item['season'] = li.getProperty('season')
        db.set_meta('last:' + series, {'season': li.getProperty('season'), 'episode': item['name']})

    PLAY['since'], PLAY['cancel'] = time.time(), False
    sid = PLAYER.prepare(resume=resume, lang=group or '', live=live)
    dispatch = cat.dispatch_play(parent, item, group, series, label)
    if not dispatch['ok']:
        common.notify('This title can only be opened inside the Sasta TV add-on.', 4000)
        PLAY['since'] = 0
        return

    kind = 'Live TV' if live else 'YouTube' if is_yt else cat.section_of(parent)[0]
    db.log_event('played', label, group, kind)
    audit.event('play_request', title=label, kind=kind, free_memory=audit.memory())

    # Build rich loading screen metadata
    eyebrow = 'RESUMING' if resume else ('LIVE TV' if live else 'YOUTUBE' if is_yt else 'STARTING')
    sub_parts = []
    if series:
        ep_tag = common.episode_tag(item)
        ep_clean = common.quality_of(item['name'])[0] or item['name']
        sub_parts.append('{0}  ·  {1}'.format(ep_tag, ep_clean) if ep_tag and ep_tag.lower() not in ep_clean.lower() else ep_clean)
    elif group and not is_yt:
        sub_parts.append(cat.title_case(group))
    qtag = li.getProperty('tag') or common.quality_of(item['name'])[1]
    if qtag and not series:
        sub_parts.append(qtag + (' · Cinema recording' if common.is_cinema_tag(qtag) else ''))
    if resume:
        sub_parts.append('From ' + common.clock(resume))
    fanart, poster = _backdrop_and_poster(li, series=series)

    overlay = _open_loading(
        eyebrow=eyebrow,
        title=clean_title,
        subtitle='  ·  '.join(sub_parts),
        phase='Connecting to stream…',
        fanart=fanart,
        poster=poster,
        is_yt=is_yt,
    )
    started = cancelled = failed_fast = False
    ticks = START_TIMEOUT * 10
    try:
        for step in range(ticks):
            if overlay.cancelled:
                cancelled = True
                break
            if PLAYER.av_started.is_set() or (PLAYER.isPlayingVideo() and xbmc.getCondVisibility('Player.HasVideo')):
                started = True
                break
            if PLAYER.error_seen.is_set():
                failed_fast = True
                break
            if dispatch['done'] and dispatch['error'] and step > 8 and not PLAYER.isPlaying() and not PLAYER.playback_started.is_set():
                failed_fast = True
                break
            if PLAYER.playback_started.is_set() or step == 18:
                overlay.setProperty('phase', 'Resuming at {0}…'.format(common.clock(resume)) if resume else 'Buffering video…')
            elif step == 80:
                overlay.setProperty('phase', 'Taking longer than usual — press Back to cancel')
            _animate_loading_bar(overlay, step)
            if monitor.waitForAbort(0.1):
                break
    finally:
        overlay.close()
        del overlay

    if cancelled:
        PLAY['cancel'], PLAY['since'] = True, 0
        if PLAYER.isPlaying():
            PLAYER.stop()
        threading.Thread(target=stop_late_arrival, daemon=True).start()
        audit.event('play_cancelled', title=label)
        common.notify('Cancelled', 2000)
        return
    if not started:
        PLAY['cancel'], PLAY['since'] = True, 0
        threading.Thread(target=stop_late_arrival, daemon=True).start()
        audit.event('play_timeout', title=label, seconds=0 if failed_fast else START_TIMEOUT)
        common.notify('Stream unavailable right now. Try another copy or title.', 4500)
        return

    startup_ms = int((time.time() - PLAY['since']) * 1000) if PLAY['since'] else 0
    audit.event('play_started', title=label, kind=kind, startup_ms=startup_ms)
    threading.Thread(target=follow, args=(key, label, group, kind, live, sid), daemon=True).start()


def next_episode(li):
    """The episode after this one in its season, as a ListItem, or None when it is the last or not part of a show."""
    series, parent = li.getProperty('series'), li.getProperty('parent')
    if not series or not parent:
        return None
    try:
        raw = cat.get_dir(parent)
    except Exception:
        return None
    nxt_page = next((i['url'] for i in raw if i['t'] == 'next'), None)
    items = [i for i in cat.showable(raw) if i['t'] == 'play']
    if not nxt_page:
        items = sorted(items, key=lambda i: cat.natural_key(i['name']))
    keys = [db.play_key(i) for i in items]
    key = db.play_key(common.item_of(li))
    if key not in keys:
        return None
    idx = keys.index(key) + 1
    if idx < len(items):
        following, target_parent = items[idx], parent
    elif nxt_page and nxt_page != parent:
        try:
            more = [i for i in cat.showable(cat.get_dir(nxt_page)) if i['t'] == 'play']
        except Exception:
            return None
        if not more:
            return None
        following, target_parent = more[0], nxt_page
    else:
        return None
    out = common.list_item(following, target_parent, li.getProperty('group') or None, series=series)
    if li.getProperty('season'):
        out.setProperty('season', li.getProperty('season'))
    fanart, poster = _backdrop_and_poster(li, series=series)
    if not out.getArt('thumb') and (fanart or poster):
        out.setArt({'thumb': fanart or poster})
    return out


class NextUp(xbmcgui.WindowXMLDialog):
    """Netflix-style Up Next card with episode still, synopsis, Watch Credits / Stay Here, and sweeping countdown CTA."""

    STAY_BTN = 300
    NEXT_BTN = 301
    FILL_CTRL = 302

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.choice = None

    def onClick(self, control_id):
        self.choice = 'next' if control_id == self.NEXT_BTN else 'credits'
        self.close()

    def onAction(self, action):
        if action.getId() in common.ACTION_BACK:
            self.choice = 'credits'
            self.close()


def offer_next(nxt, post_play=False):
    """Show the Netflix-style Next Episode card (over the last minute of video, or right as an episode ends).
    Returns True to play the next episode now; False when the viewer chooses Watch Credits / Stay Here / Back."""
    monitor = xbmc.Monitor()
    dialog = NextUp(common.skin('next'), common.ADDON_PATH, 'Default', '1080i')
    ep_tag = common.episode_tag(common.item_of(nxt))
    dialog.setProperty('eyebrow', 'UP NEXT  ·  {0}'.format(ep_tag) if ep_tag else 'UP NEXT')
    dialog.setProperty('next', nxt.getLabel())
    dialog.setProperty('plot', common.shorten(nxt.getProperty('plot') or nxt.getProperty('series') or '', 120))
    dialog.setProperty('thumb', nxt.getArt('thumb') or nxt.getArt('fanart') or '')
    dialog.setProperty('length', nxt.getProperty('length') or '')
    dialog.setProperty('stay_label', 'Stay here' if post_play else 'Watch credits')
    dialog.setProperty('button', 'Next episode')
    dialog.show()
    steps = NEXT_IN * 4
    try:
        for n in range(steps + 1):
            if dialog.choice:
                break
            if not post_play and not PLAYER.isPlayingVideo():
                break
            secs = max(0, NEXT_IN - n // 4)
            dialog.setProperty('button', 'Next episode in {0}s'.format(secs) if n < steps else 'Next episode')
            try:
                fill = dialog.getControl(NextUp.FILL_CTRL)
                width = int(310 * n / steps)
                fill.setWidth(max(width, 24))
                fill.setVisible(width >= 24)
            except (RuntimeError, TypeError):
                pass
            if monitor.waitForAbort(0.25):
                return False
    finally:
        dialog.close()
        del dialog
    if dialog.choice == 'credits':
        return False
    if not post_play and dialog.choice is None and not PLAYER.isPlayingVideo():
        return False
    return True


def countdown(nxt):
    """Post-episode countdown using the unified Netflix NextUp card instead of stock DialogProgress."""
    return offer_next(nxt, post_play=True)


def time_left(player=None):
    """Seconds left in the playing video, or None while unknown (and for clips too short to have end titles)."""
    player = player or PLAYER
    try:
        total = player.getTotalTime()
        return total - player.getTime() if total > 300 else None
    except Exception:
        return None


def autoplay_after(li, window=None):
    """Follow an episode to its end, continuing episode after episode until the viewer stops or the season ends."""
    monitor = xbmc.Monitor()
    while True:
        if monitor.waitForAbort(3):
            return
        nxt, looked, skip = None, False, False
        while PLAYER.isPlayingVideo() and not (window is not None and window.closed):
            left = time_left(PLAYER) if not looked else None
            if left is not None and 0 < left <= NEXT_AT:
                looked, nxt = True, next_episode(li)
                if nxt is not None:
                    audit.event('next_button', title=nxt.getLabel(), left=int(left))
                    skip = offer_next(nxt, post_play=False)
                    if skip:
                        break
            if monitor.waitForAbort(1):
                return
        if window is not None and window.closed:
            return
        if skip:
            try:
                duration = PLAYER.getTotalTime()
                db.update_progress(db.play_key(common.item_of(li)), duration, duration)
            except Exception:
                pass
            db.log_event('skipped credits', li.getProperty('name'), li.getProperty('group') or None, 'Autoplay')
        else:
            if monitor.waitForAbort(1.2) or (window is not None and window.closed):
                return
            if PLAY['ended'] != 'natural':
                return
            nxt = nxt if looked else next_episode(li)
            if nxt is None:
                return
            audit.event('autoplay_offer', title=nxt.getLabel())
            if not countdown(nxt):
                db.log_event('stayed', nxt.getProperty('name'), li.getProperty('group') or None, 'Autoplay')
                return
        common.BUSY['on'] = True
        try:
            start(nxt)
        finally:
            common.BUSY['on'] = False
        if not PLAYER.isPlaying():
            return
        li = nxt


def follow_until_done(window):
    """Wait while a movie plays from a title page, so the page can refresh its Resume button afterwards."""
    monitor = xbmc.Monitor()
    while PLAYER.isPlayingVideo() and not window.closed:
        if monitor.waitForAbort(1):
            return


def play_trailer(video_id, title, fanart='', poster=''):
    if not yt.ensure_installed('play trailers'):
        return
    monitor = xbmc.Monitor()
    if PLAYER.isPlaying():
        PLAYER.stop()
        monitor.waitForAbort(0.3)
    PLAY['since'], PLAY['cancel'] = time.time(), False
    sid = PLAYER.prepare(resume=0, lang='', live=True)
    overlay = _open_loading(
        eyebrow='OFFICIAL TRAILER',
        title=title,
        subtitle='YouTube  ·  Ad-free',
        phase='Starting trailer…',
        fanart=fanart,
        poster=poster,
        is_yt=True,
    )
    PLAYER.play('plugin://plugin.video.youtube/play/?video_id=' + video_id)
    started = cancelled = False
    try:
        for step in range(250):
            if overlay.cancelled:
                cancelled = True
                break
            if PLAYER.av_started.is_set() or (PLAYER.isPlayingVideo() and xbmc.getCondVisibility('Player.HasVideo')):
                started = True
                break
            if PLAYER.error_seen.is_set():
                break
            _animate_loading_bar(overlay, step)
            if monitor.waitForAbort(0.1):
                break
    finally:
        overlay.close()
        del overlay
    if cancelled:
        PLAY['cancel'], PLAY['since'] = True, 0
        if PLAYER.isPlaying():
            PLAYER.stop()
        threading.Thread(target=stop_late_arrival, daemon=True).start()
        return
    if started:
        threading.Thread(target=follow, args=(None, title + ' (trailer)', None, 'Trailer', True, sid), daemon=True).start()


def watch_trailer(li):
    """Play the trailer of a movie or show inside a single seamless Netflix loading screen."""
    if not yt.ensure_installed('play trailers'):
        return
    name = li.getProperty('show') or li.getProperty('name') or li.getLabel()
    show = li.getProperty('t') == 'folder'
    clean_name = meta_lib.split_title(name)[0] or common.quality_of(name)[0] or name
    fanart, poster = _backdrop_and_poster(li, show=show)

    known = li.getProperty('trailer')
    holder = {'key': known if (known and known != 'find') else '', 'title': clean_name, 'done': False}

    def resolve():
        try:
            key, title = holder['key'], holder['title']
            if not key and meta_lib.enabled():
                data = meta_lib.lookup(name, show, lang=li.getProperty('group'))
                if data:
                    key = data.get('trailer') or ''
                    title = data.get('title') or title
                    common.apply_details(li, data)
            if not key:
                key = db.meta('trailer:' + name) or ''
            if not key:
                short, year = meta_lib.split_title(name)
                title = short or title
                key = yt.trailer(short, year, show) or ''
                if key:
                    db.set_meta('trailer:' + name, key)
            holder['key'], holder['title'] = key, title
        except Exception as e:
            cat.log('trailer lookup failed: {0}'.format(e))
        finally:
            holder['done'] = True

    if holder['key']:
        holder['done'] = True
    else:
        threading.Thread(target=resolve, daemon=True).start()

    monitor = xbmc.Monitor()
    overlay = _open_loading(
        eyebrow='OFFICIAL TRAILER',
        title=clean_name,
        subtitle='Looking up trailer…' if not holder['done'] else 'YouTube  ·  Ad-free',
        phase='Finding official trailer…' if not holder['done'] else 'Starting trailer…',
        fanart=fanart,
        poster=poster,
        is_yt=True,
    )
    launched = started = cancelled = False
    sid = None
    try:
        for step in range(300):
            if overlay.cancelled:
                cancelled = True
                break
            if holder['done'] and not launched:
                if not holder['key']:
                    break
                if PLAYER.isPlaying():
                    PLAYER.stop()
                    monitor.waitForAbort(0.2)
                PLAY['since'], PLAY['cancel'] = time.time(), False
                sid = PLAYER.prepare(resume=0, lang='', live=True)
                overlay.setProperty('title', holder['title'])
                overlay.setProperty('subtitle', 'YouTube  ·  Ad-free')
                overlay.setProperty('phase', 'Starting trailer…')
                PLAYER.play('plugin://plugin.video.youtube/play/?video_id=' + holder['key'])
                launched = True
            if launched:
                if PLAYER.av_started.is_set() or (PLAYER.isPlayingVideo() and xbmc.getCondVisibility('Player.HasVideo')):
                    started = True
                    break
                if PLAYER.error_seen.is_set():
                    break
            _animate_loading_bar(overlay, step)
            if monitor.waitForAbort(0.1):
                break
    finally:
        overlay.close()
        del overlay

    if cancelled:
        if launched:
            PLAY['cancel'], PLAY['since'] = True, 0
            if PLAYER.isPlaying():
                PLAYER.stop()
            threading.Thread(target=stop_late_arrival, daemon=True).start()
        return
    if not holder['key']:
        common.notify('No trailer found for ' + clean_name)
        return
    if started:
        db.log_event('trailer', name, li.getProperty('group') or None, 'Trailer')
        threading.Thread(target=follow, args=(None, holder['title'] + ' (trailer)', None, 'Trailer', True, sid), daemon=True).start()


# ---------- downloads (touch screens) ----------

def can_download(li):
    """Movies and episodes from the catalogue; not live channels or YouTube videos."""
    if not common.TOUCH or li.getProperty('t') != 'play':
        return False
    item = common.item_of(li)
    return not cat.is_live(item) and not yt.is_youtube(item.get('url')) and bool(cat.play_url(li.getProperty('parent'), item))


def capture(li):
    """Capture the stream's real HTTP URL by starting muted and stopping as soon as Kodi resolves the file."""
    item, parent = common.item_of(li), li.getProperty('parent')
    target = cat.play_url(parent, item)
    if not target:
        return None
    monitor = xbmc.Monitor()
    if PLAYER.isPlaying():
        PLAYER.stop()
        monitor.waitForAbort(0.5)
    muted = xbmc.getCondVisibility('Player.Muted')
    if not muted:
        xbmc.executebuiltin('Mute')
    PLAY['cancel'] = True
    fanart, poster = _backdrop_and_poster(li)
    overlay = _open_loading(
        eyebrow='DOWNLOAD',
        title=li.getLabel(),
        subtitle='Preparing offline copy…',
        phase='Resolving video link…',
        fanart=fanart,
        poster=poster,
    )
    threading.Thread(target=lambda: cat.rpc('Files.GetDirectory', {'directory': target}, priority=True), daemon=True).start()
    found = None
    try:
        for step in range(START_TIMEOUT * 10):
            if overlay.cancelled or monitor.waitForAbort(0.1):
                break
            _animate_loading_bar(overlay, step)
            if PLAYER.isPlaying():
                try:
                    found = PLAYER.getPlayingFile()
                except Exception:
                    found = None
                if found:
                    break
    finally:
        overlay.close()
        del overlay
        if PLAYER.isPlaying():
            PLAYER.stop()
        threading.Thread(target=stop_late_arrival, daemon=True).start()
        monitor.waitForAbort(0.4)
        if not muted and xbmc.getCondVisibility('Player.Muted'):
            xbmc.executebuiltin('Mute')
    if not found or not found.lower().startswith('http'):
        audit.event('download_capture_failed', title=li.getLabel(), got=(found or '')[:40])
        return None
    url, _, extra = found.partition('|')
    headers = dict(parse_qsl(extra)) if extra else {}
    return url, headers


def download(li):
    """Queue a title for the background service to fetch."""
    item = common.item_of(li)
    key = db.play_key(item)
    existing = dl.find(key)
    if existing and existing.get('state') == 'done':
        common.notify('Already downloaded. It is on the Downloads tab.')
        return False
    got = capture(li)
    if not got:
        xbmcgui.Dialog().ok('Stream', 'This title could not be prepared for download. Try again, or try another title.')
        return False
    series = li.getProperty('series') or ''
    label = '{0} · {1}'.format(series, item['name']) if series else li.getLabel()
    dl.add(key, got[0], got[1], item, li.getProperty('parent'), li.getProperty('group'), series, label,
           plot=li.getProperty('plot'), meta=li.getProperty('meta'))
    audit.event('download_queued', title=label)
    db.log_event('downloaded', label, li.getProperty('group') or None, cat.section_of(li.getProperty('parent'))[0])
    common.notify('Downloading {0}. Continues in the background.'.format(label), 5000)
    return True


def download_tile(entry):
    """A tile on the Downloads tab: plays the saved file, or shows how far its download has got."""
    item = dict(entry['item'])
    thumb = dl.thumb_path(entry)
    if thumb:
        item['img'] = thumb
    position, duration, done = db.progress(entry['key'])
    watched = int(100 * position / duration) if duration and position > 30 and not done else 0
    finished = entry.get('state') == 'done'
    li = common.list_item(item, entry['parent'], entry.get('group') or None, meta=dl.status(entry),
                          label=entry['label'], progress=watched if finished else dl.percent(entry))
    li.setProperty('t', 'download')
    li.setProperty('did', entry['id'])
    li.setProperty('trailer', '')
    li.setProperty('plot', entry.get('plot') or item.get('plot', ''))
    if finished:
        li.setProperty('hint', ('Tap  Resume' if watched else 'Tap  Play') + '     Press and hold  Delete')
    else:
        li.setProperty('hint', 'Press and hold  Cancel or continue')
    return li


def play_download(li, restart=False):
    entry = dl.load(li.getProperty('did'))
    if not entry or entry.get('state') != 'done' or not os.path.exists(dl.video_path(entry)):
        common.notify('Still downloading' if entry and entry.get('state') != 'done' else 'This download is missing')
        return
    key, label = entry['key'], entry['label']
    position, _, done = db.progress(key)
    resume = position if (not restart and not done and position > 30) else 0
    item = xbmcgui.ListItem(label=label)
    item.setArt({'thumb': dl.thumb_path(entry)})
    db.add_history(entry['item'], entry['parent'], entry.get('group') or None, entry.get('series') or None, label)
    PLAY['cancel'], PLAY['since'] = False, time.time()
    sid = PLAYER.prepare(resume=resume, lang=entry.get('group') or '', live=False)
    PLAYER.play(dl.video_path(entry), item)
    kind = cat.section_of(entry['parent'])[0]
    db.log_event('played', label, entry.get('group') or None, kind, 'downloaded copy')
    threading.Thread(target=follow, args=(key, label, entry.get('group') or None, kind, False, sid), daemon=True).start()
