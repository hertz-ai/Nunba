"""The built-in agents' card pictures are files the page ships (owner 12-04: "For the 7 default
agents I donlt see any image in agents listing page").

Every built-in named /static/media/<name>.png since the first commit; none of those files ever
existed (the page's build hashes what it imports, and nothing imported them), so all seven cards
drew a broken image (build #25: all seven 404).  A picture is served from the page's own root,
which is landing-page/public, so each path must name a file there.  Seven different pictures:
one stock picture on most cards was the earlier complaint (#125).
"""
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

PUBLIC = os.path.join(PROJECT_ROOT, 'landing-page', 'public')


def _builtins():
    from routes.chatbot_routes import CLOUD_AGENTS, LOCAL_AGENTS
    return list(LOCAL_AGENTS) + list(CLOUD_AGENTS)


def test_every_builtin_picture_is_a_file_the_page_ships():
    missing = []
    for agent in _builtins():
        path = agent.get('avatar') or ''
        on_disk = os.path.join(PUBLIC, *path.lstrip('/').split('/'))
        if not path.startswith('/') or not os.path.isfile(on_disk):
            missing.append((agent['name'], path))
    assert not missing, f'built-in pictures the page does not ship: {missing}'


def test_no_two_builtins_share_a_picture():
    pictures = [agent.get('avatar') for agent in _builtins()]
    assert len(set(pictures)) == len(pictures), pictures
