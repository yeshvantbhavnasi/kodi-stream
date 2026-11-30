# Modern Netflix-style dark-glass ActionSheet modal replacing stock Kodi Estuary context and select popups.
import re

import xbmcgui

import catalogue as cat
import common
import db
import downloads as dl
import meta as meta_lib
import player
import recs
import youtube as yt

TRAILING_PARENS = re.compile(r'^(.*?)\s{2,}\(([^()]+)\)\s*$')
TRAILING_COLOR = re.compile(r'^(.*?)\s{2,}\[COLOR[^\]]*\](.*?)\[/COLOR\]\s*$', re.I)


class ActionSheet(xbmcgui.WindowXMLDialog):
    """Dark-glass Netflix modal menu for Hold-OK actions, Browse pickers, Year/A-Z filters, and Profile switching."""

    CLOSE_BTN = 601
    LIST_ID = 610

    def setup(self, heading, options, subheading='', preselect=0):
        self.heading = heading or 'Stream'
        self.subheading = subheading or ''
        self.options = list(options or [])
        self.preselect = max(0, min(int(preselect or 0), max(0, len(self.options) - 1)))
        self.choice = -1

    def onInit(self):
        self.setProperty('heading', self.heading)
        self.setProperty('subheading', self.subheading)
        ctrl = self.getControl(self.LIST_ID)
        ctrl.reset()
        items = []
        for raw in self.options:
            if isinstance(raw, dict):
                label, badge = raw.get('label', ''), raw.get('badge', '')
            else:
                text = str(raw)
                badge = ''
                m_col = TRAILING_COLOR.match(text)
                m_par = TRAILING_PARENS.match(text) if not m_col else None
                if m_col:
                    label, badge = m_col.group(1), common.strip_kodi_tags(m_col.group(2))
                elif m_par:
                    label, badge = m_par.group(1), m_par.group(2)
                else:
                    label = text
            li = xbmcgui.ListItem(label=label)
            if badge:
                li.setProperty('badge', badge)
            items.append(li)
        ctrl.addItems(items)
        if items:
            ctrl.selectItem(self.preselect)
            self.setFocusId(self.LIST_ID)

    def onClick(self, control_id):
        if control_id == self.CLOSE_BTN:
            self.choice = -1
            self.close()
        elif control_id == self.LIST_ID:
            pos = self.getControl(self.LIST_ID).getSelectedPosition()
            if 0 <= pos < len(self.options):
                self.choice = pos
            self.close()

    def onAction(self, action):
        if action.getId() in common.ACTION_BACK:
            self.choice = -1
            self.close()


def select_dialog(heading, options, subheading='', preselect=0):
    """Show the Netflix-style ActionSheet and return the chosen index (0..N-1), or -1 if dismissed."""
    if not options:
        return -1
    dlg = ActionSheet(common.skin('menu'), common.ADDON_PATH, 'Default', '1080i')
    dlg.setup(heading, options, subheading=subheading, preselect=preselect)
    was_busy, common.BUSY['on'] = common.BUSY['on'], False
    common.OPEN['grids'] += 1
    try:
        dlg.doModal()
    finally:
        common.BUSY['on'] = was_busy
        common.OPEN['grids'] -= 1
    picked = dlg.choice
    del dlg
    return picked


def action_menu(heading, options, subheading=''):
    return select_dialog(heading, options, subheading=subheading, preselect=0)


def details(li):
    """Rating, overview, reviews and trailer for a title."""
    name = li.getProperty('name') or li.getLabel()
    if not meta_lib.enabled():
        xbmcgui.Dialog().ok('Stream', 'Ratings, reviews and trailers are switched off because no TMDb key is available.')
        return
    data = meta_lib.lookup(name, li.getProperty('t') == 'folder', lang=li.getProperty('group'))
    if not data:
        common.notify('No details found for this title')
        return
    common.apply_details(li, data)
    facts = [meta_lib.rating_text(data) + (' (IMDb)' if data.get('imdb_rating') else ''),
             data.get('year') or '',
             meta_lib.length_text(data),
             ', '.join(data.get('genres', [])[:3])]
    subheading = '  ·  '.join(f for f in facts if f)
    title_text = data.get('title') or common.quality_of(name)[0] or name
    reviews = data.get('reviews') or []
    while True:
        options = [('overview', 'Read full synopsis & cast')]
        if data.get('trailer'):
            options.append(('trailer', 'Play official trailer'))
        if reviews:
            options.append(('reviews', 'Read viewer reviews  ({0})'.format(len(reviews))))
        choice = select_dialog(title_text, [label for _, label in options], subheading=subheading)
        if choice < 0:
            return
        action = options[choice][0]
        if action == 'overview':
            text = data.get('overview') or 'No overview available.'
            if meta_lib.people_text(data):
                text += '\n\n' + meta_lib.people_text(data)
            xbmcgui.Dialog().textviewer(title_text, text)
        elif action == 'reviews':
            text = '\n\n'.join('[B]{0}[/B]\n{1}'.format(r['author'] or 'Review', r['text']) for r in reviews)
            xbmcgui.Dialog().textviewer('Reviews · ' + title_text, text)
        else:
            player.play_trailer(
                data['trailer'],
                title_text,
                fanart=data.get('backdrop') or li.getArt('fanart') or '',
                poster=data.get('poster') or li.getArt('thumb') or '',
            )
            return


def download_menu(li):
    """Long press on a Downloads tile. Returns 'changed' when the tab should be redrawn."""
    entry = dl.load(li.getProperty('did'))
    if not entry:
        return 'changed'
    if entry.get('state') == 'done':
        position, _, done = db.progress(entry['key'])
        options = [('play', 'Resume' if position > 30 and not done else 'Play')]
        if position > 30:
            options.append(('restart', 'Play from the beginning'))
        options.append(('delete', 'Delete download'))
    else:
        options = []
        if entry.get('state') in ('expired', 'failed'):
            options.append(('again', 'Continue download'))
        options.append(('delete', 'Cancel download'))
    choice = action_menu(entry.get('label') or li.getLabel(), [label for _, label in options], subheading=dl.status(entry))
    if choice < 0:
        return None
    action = options[choice][0]
    if action in ('play', 'restart'):
        player.play_download(li, restart=action == 'restart')
        return None
    if action == 'again':
        source = common.list_item(entry['item'], entry['parent'], entry.get('group') or None, series=entry.get('series') or None)
        got = player.capture(source)
        if not got:
            xbmcgui.Dialog().ok('Stream', 'The title could not be reached. Check the connection and try again.')
            return None
        dl.add(entry['key'], got[0], got[1], entry['item'], entry['parent'], entry.get('group'), entry.get('series'), entry['label'])
        common.notify('Continuing ' + entry['label'])
        return 'changed'
    if xbmcgui.Dialog().yesno('Stream', '{0} {1}?'.format('Delete' if entry.get('state') == 'done' else 'Cancel the download of', entry['label'])):
        dl.cancel(entry)
        common.notify('Removed ' + entry['label'], 2500)
        return 'changed'
    return None


def context_menu(li, in_grid, open_title_fn, open_grid_fn, activate_fn):
    """Long-press / menu-key actions in the Netflix ActionSheet. Returns 'home', 'changed' or None."""
    kind = li.getProperty('t')
    if kind == 'download':
        return download_menu(li)
    heading = common.strip_kodi_tags(li.getLabel()) or li.getProperty('name') or 'Options'
    sub = common.strip_kodi_tags(li.getProperty('meta') or '')
    if kind not in ('play', 'folder') or li.getLabel() == 'See all ›':
        return 'home' if in_grid and action_menu(heading, ['Go to Home'], subheading=sub) == 0 else None
    item, parent, group = common.item_of(li), li.getProperty('parent'), li.getProperty('group') or None
    if kind == 'folder' and cat.is_category(item.get('url', '')):
        options = [('open', 'Open')]
        if not in_grid and li.getProperty('row_url'):
            options.append(('browse_row', 'See all in ' + (li.getProperty('row_title') or 'this section')))
        if in_grid:
            options.append(('home', 'Go to Home'))
        choice = action_menu(heading, [label for _, label in options], subheading=sub)
        if choice < 0:
            return None
        picked = options[choice][0]
        if picked == 'browse_row':
            return 'home' if open_grid_fn(li.getProperty('row_title') or group or 'Browse', url=li.getProperty('row_url'), group=group) else None
        return 'home' if picked == 'home' or activate_fn(li) else None

    section = cat.section_of(parent)[0]
    channel = li.getProperty('channel')
    if channel:
        options = [('open', 'Open channel'), ('unsubscribe', 'Unsubscribe from ' + item['name'])]
        if in_grid:
            options.append(('home', 'Go to Home'))
        choice = action_menu(heading, [label for _, label in options], subheading='YouTube Channel')
        if choice < 0:
            return None
        if options[choice][0] == 'unsubscribe':
            db.toggle_channel(channel, item['name'])
            common.notify('Unsubscribed from ' + item['name'], 2500)
            return 'changed'
        return 'home' if options[choice][0] == 'home' or activate_fn(li) else None

    video = kind == 'play' and yt.is_youtube(item.get('url'))
    listed = db.in_mylist(item['name'])
    rating = db.rating(item['name'])
    options = [
        ('open', 'Play' if kind == 'play' else 'Open'),
        ('list', 'Remove from My List' if listed else 'Add to My List'),
        ('like', 'Remove like' if rating > 0 else 'Like'),
        ('dislike', 'Remove dislike' if rating < 0 else 'Not for me'),
    ]
    if common.is_title(li):
        options.insert(1, ('trailer', 'Watch trailer'))
        options.insert(2, ('info', 'Synopsis, cast & reviews'))
    if video:
        options.insert(1, ('subscribe', 'Subscribe to channel'))
    key = db.play_key(item) if kind == 'play' else None
    position, _, done = db.progress(key) if key else (0, 0, False)
    if key and not cat.is_live(item) and position > 30:
        options[0] = ('open', 'Resume from ' + common.clock(position))
        options.insert(1, ('restart', 'Play from the beginning'))
        if not done:
            options.append(('clear', 'Remove from Continue Watching'))
    if key and li.getProperty('saved') and db.in_history(key):
        options.append(('forget', 'Remove from Watch History'))
    if li.getProperty('suggestion'):
        options.append(('dismiss', 'Not interested'))
    if player.can_download(li):
        saved = dl.find(key)
        options.insert(
            1,
            ('download', 'Downloaded ✓' if saved and saved.get('state') == 'done'
             else 'Downloading…' if saved and saved.get('state') in dl.ACTIVE else 'Download'),
        )
    if not in_grid and li.getProperty('row_url'):
        options.append(('browse_row', 'See all in ' + (li.getProperty('row_title') or 'this section')))
    if in_grid:
        options.append(('home', 'Go to Home'))

    choice = action_menu(heading, [label for _, label in options], subheading=sub)
    if choice < 0:
        return None
    action = options[choice][0]
    if action == 'browse_row':
        return 'home' if open_grid_fn(li.getProperty('row_title') or group or 'Browse', url=li.getProperty('row_url'), group=group) else None
    if action == 'open':
        return 'home' if (open_title_fn(li) if kind == 'folder' and common.is_title(li) else activate_fn(li)) else None
    if action == 'restart':
        player.start(li, restart=True)
        return None
    if action == 'download':
        saved = dl.find(key)
        if saved and saved.get('state') in ('done',) + dl.ACTIVE:
            common.notify('It is on the Downloads tab')
            return None
        player.download(li)
        return 'changed'
    if action == 'info':
        details(li)
        return None
    if action == 'trailer':
        player.watch_trailer(li)
        return None
    if action == 'subscribe':
        try:
            found = yt.channel_of(yt.video_id(item['url']))
        except Exception as e:
            cat.log('channel lookup failed: {0}'.format(e))
            found = None
        if not found:
            common.notify('Could not find the channel of this video')
            return None
        channel_id, channel_name = found
        if db.is_subscribed(channel_id):
            if select_dialog(channel_name, ['Unsubscribe', 'Keep subscription'], subheading='You follow this channel') == 0:
                db.toggle_channel(channel_id, channel_name)
                common.notify('Unsubscribed from ' + channel_name, 2500)
                return 'changed'
            return None
        db.toggle_channel(channel_id, channel_name, item.get('img', ''))
        db.log_event('subscribed', channel_name, 'YouTube', 'channel')
        common.notify('Subscribed to {0}. New videos appear on the YouTube tab.'.format(channel_name), 4000)
        return 'changed'
    if action == 'list':
        added = db.toggle_mylist(item, parent, group)
        db.log_event('listed' if added else 'unlisted', item['name'], group, section)
        common.notify('Added to My List' if added else 'Removed from My List', 2500)
        return 'changed'
    if action in ('like', 'dislike'):
        wanted = 1 if action == 'like' else -1
        value = 0 if rating == wanted else wanted
        db.rate(item, parent, group, value)
        db.set_meta('recs_dirty', True)
        recs.mark_dirty()
        if value:
            db.log_event('liked' if value > 0 else 'disliked', item['name'], group, section)
        common.notify({1: 'Liked', -1: 'Marked Not for me', 0: 'Rating removed'}[value], 2500)
        return 'changed'
    if action == 'dismiss':
        db.dismiss(item['name'])
        db.log_event('dismissed', item['name'], group, section)
        recs.mark_dirty()
        return 'changed'
    if action == 'clear':
        db.clear_progress(key)
        common.notify('Removed from Continue Watching', 2500)
        return 'changed'
    if action == 'forget':
        if li.getProperty('folded'):
            db.forget_show(li.getProperty('series'), group)
        else:
            db.forget(key)
        common.notify('Removed from Watch History', 2500)
        return 'changed'
    return 'home'
