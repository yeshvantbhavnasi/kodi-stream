# First-run setup wizard, profile switcher, reset helper, and sports matching.
import os
import re
import shutil
import socket

import xbmcgui

import ai
import audit
import catalogue as cat
import common
import db
import dialogs
import recs


def online(timeout=3):
    try:
        socket.create_connection(('sastatv.com', 443), timeout).close()
        return True
    except OSError:
        return False


def onboarding(first_run):
    """Ask for languages, genres, sports and a few liked titles. Returns True when something was saved."""
    dialog = xbmcgui.Dialog()
    profile = db.meta('profile') or {}
    if first_run:
        dialog.ok(
            'Welcome to Stream',
            'Five quick questions set up your home screen and recommendations.\n'
            'You can change the answers later under Settings.\n\n'
            'Stream tells its developer when it is first installed, and emails a problem report with its '
            'activity log if it crashes. This can be switched off under Settings.',
        )

    def ask(title, options, saved_key):
        preset = [n for n, o in enumerate(options) if o in profile.get(saved_key, [])]
        picked = dialog.multiselect(title, options, preselect=preset)
        return None if picked is None else [options[n] for n in picked]

    languages = ask('1 of 5 · Which languages do you watch?', db.LANGUAGES, 'languages')
    if languages is None:
        if first_run:
            db.set_meta('profile', {'languages': [], 'genres': [], 'sports': [], 'people': []})
        return first_run
    if len(languages) > 1:
        previous = profile.get('languages', [])
        start = languages.index(previous[0]) if previous and previous[0] in languages else 0
        first = dialogs.select_dialog('Which language should come first?', languages, preselect=start)
        if first > 0:
            languages.insert(0, languages.pop(first))
        if len(languages) > 2:
            rest = languages[1:]
            second = dialogs.select_dialog('And second?', rest)
            if second > 0:
                rest.insert(0, rest.pop(second))
            languages = languages[:1] + rest
    genres = ask('2 of 5 · What do you like to watch?', list(ai.GENRES), 'genres')
    sports = ask('3 of 5 · Which sports do you follow?', list(common.SPORTS), 'sports')
    db.set_meta('profile', {
        'languages': languages,
        'genres': profile.get('genres', []) if genres is None else genres,
        'sports': profile.get('sports', []) if sports is None else sports,
        'people': profile.get('people', []),
    })
    db.set_meta('recs_dirty', True)
    recs.mark_dirty()

    # Load the chosen languages so there are real titles to pick from.
    busy = xbmcgui.DialogProgressBG()
    busy.create('Stream', 'Loading titles in your languages…')
    try:
        for root in (cat.URLS['movies'], cat.URLS['web_series']):
            folders = [f for f in cat.get_dir(root) if f['t'] == 'folder']
            for folder in db.only_chosen(folders, lambda f: f['name']):
                cat.index(folder['url'], cat.get_dir(folder['url']))
        if db.lang_match('english'):
            for url in (cat.URLS['english_movies'], cat.URLS['english_tv']):
                cat.index(url, cat.get_dir(url))
    except Exception as e:
        cat.log('setup load failed: {0}'.format(e))
    finally:
        busy.close()

    people = ask_people(dialog, profile.get('people', []), languages)
    if people is not None:
        current = db.meta('profile') or {}
        current['people'] = people
        db.set_meta('profile', current)
    choices = db.only_chosen(db.titles_in([], 400), lambda e: e.get('group'))[:40]
    if choices:
        labels = ['{0}  [COLOR FF888888]{1}[/COLOR]'.format(e['item']['name'], cat.title_case(e.get('group') or '')) for e in choices]
        picked = dialog.multiselect('5 of 5 · Pick any you like (optional)', labels)
        for n in picked or []:
            entry = choices[n]
            db.rate(entry['item'], entry['parent'], entry.get('group'), 1)
            db.log_event('liked', entry['item']['name'], entry.get('group'), cat.section_of(entry['parent'])[0])
    return True


def ask_people(dialog, current, languages):
    """'4 of 5': a multiselect of the actors and directors seen most in the chosen languages."""
    TYPE = 'Type a name…'
    options = list(current)
    options += [n for n in db.top_people(languages, 30) if n not in options]
    options.append(TYPE)
    preset = [n for n, o in enumerate(options) if o in current]
    picked = dialog.multiselect('4 of 5 · Favourite actors or directors (optional)', options, preselect=preset)
    if picked is None:
        return None
    people = [options[n] for n in picked if options[n] != TYPE]
    if any(options[n] == TYPE for n in picked):
        typed = dialog.input('Actors or directors, separated by commas')
        people += [t.strip() for t in (typed or '').split(',') if t.strip() and t.strip() not in people]
    db.set_meta('recs_dirty', True)
    recs.mark_dirty()
    return people[:20]


def reset_everything():
    """Erase every profile and everything Stream has saved on this device, keeping API keys and activity log."""
    keep = ('settings.xml', 'stream.log', 'session.open')
    for name in sorted(os.listdir(db.PROFILE)):
        if name in keep:
            continue
        path = os.path.join(db.PROFILE, name)
        try:
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
        except Exception as e:
            cat.log('reset could not remove {0}: {1}'.format(name, e))
    cat._cache.clear()
    cat.state.clear()
    cat.state['affinity'] = {}
    db.use_profile({'id': 'default', 'name': 'Me', 'kids': False, 'pin': ''})
    audit.event('reset')


def add_profile():
    dialog = xbmcgui.Dialog()
    name = dialog.input('Name for the new profile')
    if not name:
        return None
    kids = dialog.yesno('Stream', 'Is this a kids profile?\nKids profiles only show children\'s titles and channels.')
    pin = dialog.input('PIN needed to leave this kids profile (optional)', type=xbmcgui.INPUT_NUMERIC) if kids else ''
    profiles = db.list_profiles()
    base = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-') or 'profile'
    pid, n = base, 2
    while any(p['id'] == pid for p in profiles) or pid == 'default':
        pid, n = '{0}-{1}'.format(base, n), n + 1
    profile = {'id': pid, 'name': name, 'kids': bool(kids), 'pin': pin or ''}
    db.save_profiles(profiles + [profile])
    return profile


def choose_profile(force=False):
    """Ask who is watching in our Netflix ActionSheet. Single profile opens straight away unless forced."""
    profiles = db.list_profiles()
    if len(profiles) == 1 and not force:
        return profiles[0]
    labels = [
        {'label': p['name'], 'badge': 'Kids' if p.get('kids') else ''}
        for p in profiles
    ] + [{'label': '+ Add Profile', 'badge': 'New'}]
    choice = dialogs.select_dialog("Who's watching?", labels, subheading='Select a profile')
    if choice < 0:
        return None
    if choice == len(profiles):
        return add_profile() or choose_profile(True)
    return profiles[choice]


def sport_match(name):
    """True when a sports section belongs to a sport the viewer follows (or when none were chosen)."""
    chosen = (db.meta('profile') or {}).get('sports', [])
    if not chosen:
        return True
    name = name.lower()
    return any(word in name for sport in chosen for word in common.SPORTS.get(sport, []))
