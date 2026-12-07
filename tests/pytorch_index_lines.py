"""Real lines of PyTorch's wheel index pages, for tests that must not reach
the network.

Copied 2026-12-04 from https://download.pytorch.org/whl/torch/ and
https://download.pytorch.org/whl/torchaudio/ (one fetch each).  The cp312
win_amd64 builds of torch 2.6.0, 2.14.1 and 2.15.0, a few lines a choice
must pass over (another Python, another platform, an Intel xpu build), and
the torchaudio builds the voice venvs ask about.  torchaudio 2.11.1 (F5's)
is on no index line at all.
"""

TORCH_PAGE_URL = 'https://download.pytorch.org/whl/torch/'
TORCHAUDIO_PAGE_URL = 'https://download.pytorch.org/whl/torchaudio/'

TORCH_LINES = [
    '<a href="https://download-r2.pytorch.org/whl/cpu/torch-2.14.1%2Bcpu-cp312-cp312-win_amd64.whl#sha256=c52adc3bd526ff7fc5bdcc58fc4a76e6214d09951b646ffe5256ebd7ba60cef1" data-dist-info-metadata="sha256=7014c95c3f1064f93f903ff11c3aa2df4af6d08d2ec910c30dff2415bad1c53d" data-core-metadata="sha256=7014c95c3f1064f93f903ff11c3aa2df4af6d08d2ec910c30dff2415bad1c53d" data-upload-time="2026-09-30T19:47:50Z">torch-2.14.1+cpu-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cpu/torch-2.15.0%2Bcpu-cp312-cp312-win_amd64.whl#sha256=5af9fb357790db09e62484b12032304f046c22c4b1895ca88c4cf5987ea369ca" data-dist-info-metadata="sha256=79b129cf5cfac786c4f6b07e50b593eba9bcf2507315578b717b338573892878" data-core-metadata="sha256=79b129cf5cfac786c4f6b07e50b593eba9bcf2507315578b717b338573892878" data-upload-time="2026-10-28T13:18:45Z">torch-2.15.0+cpu-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cpu/torch-2.6.0%2Bcpu-cp312-cp312-win_amd64.whl#sha256=4027d982eb2781c93825ab9527f17fbbb12dbabf422298e4b954be60016f87d8" data-dist-info-metadata="sha256=0fc88ff13b016b20f1fe3d23d03315b6e14ef5a89ba5ee23f155586c89bb6706" data-core-metadata="sha256=0fc88ff13b016b20f1fe3d23d03315b6e14ef5a89ba5ee23f155586c89bb6706" data-upload-time="2025-01-30T00:38:42Z">torch-2.6.0+cpu-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu118/torch-2.6.0%2Bcu118-cp312-cp312-win_amd64.whl#sha256=6c040e4181c5dae73b965b61394ec431c93b2018165e2be8f15fc68d44444cb3" data-dist-info-metadata="sha256=ee28c0a0e21a67bb3afe09164bfb7fde99da007e6309f2b099e02acb950d17ce" data-core-metadata="sha256=ee28c0a0e21a67bb3afe09164bfb7fde99da007e6309f2b099e02acb950d17ce" data-upload-time="2025-01-30T00:45:33Z">torch-2.6.0+cu118-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu124/torch-2.6.0%2Bcu124-cp312-cp312-win_amd64.whl#sha256=3313061c1fec4c7310cf47944e84513dcd27b6173b72a349bb7ca68d0ee6e9c0" data-dist-info-metadata="sha256=d28ac83095d1df286693d57b81219b8a23c2487a8f945964a8fe175b0e28a78d" data-core-metadata="sha256=d28ac83095d1df286693d57b81219b8a23c2487a8f945964a8fe175b0e28a78d" data-upload-time="2025-01-30T00:57:40Z">torch-2.6.0+cu124-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu126/torch-2.14.1%2Bcu126-cp312-cp312-win_amd64.whl#sha256=97e3bc87ea74367518b740d912a7f5259c25a3c8115bf5916abee1d53ff115a4" data-dist-info-metadata="sha256=1a2165a3950397ea45cb28867e2bff5e38914a4c5ffb058e75d22a2d3d29b109" data-core-metadata="sha256=1a2165a3950397ea45cb28867e2bff5e38914a4c5ffb058e75d22a2d3d29b109" data-upload-time="2026-09-30T19:59:05Z">torch-2.14.1+cu126-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu126/torch-2.6.0%2Bcu126-cp312-cp312-win_amd64.whl#sha256=b10c39c83e5d1afd639b5c9f5683b351e97e41390a93f59c59187004a9949924" data-dist-info-metadata="sha256=5e17c16e174abef2ca006a91d085c7bdc686231c7b6bd0afd58de7dff8b2739f" data-core-metadata="sha256=5e17c16e174abef2ca006a91d085c7bdc686231c7b6bd0afd58de7dff8b2739f" data-upload-time="2025-01-30T01:24:02Z">torch-2.6.0+cu126-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu130/torch-2.14.1%2Bcu130-cp312-cp312-win_amd64.whl#sha256=0a09031e93632d14ef49553acd6211ece3ae9cdc0969a369b8c24e3cc4d15be9" data-dist-info-metadata="sha256=95874f2f1aeb88ba86465225f35a6ee58a6067c9887428f6f5883c534856b97d" data-core-metadata="sha256=95874f2f1aeb88ba86465225f35a6ee58a6067c9887428f6f5883c534856b97d" data-upload-time="2026-09-30T20:25:17Z">torch-2.14.1+cu130-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu132/torch-2.14.1%2Bcu132-cp312-cp312-win_amd64.whl#sha256=882a670a7e2a17f2eb351406dc4a235455fd9256ac737752de5f1279e2a1df8c" data-dist-info-metadata="sha256=388c33fa0b7101fc19a0390c4c40183fe49fda00771f9a9f897fdc022f07fa0a" data-core-metadata="sha256=388c33fa0b7101fc19a0390c4c40183fe49fda00771f9a9f897fdc022f07fa0a" data-upload-time="2026-09-30T21:10:37Z">torch-2.14.1+cu132-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu132/torch-2.15.0%2Bcu132-cp312-cp312-win_amd64.whl#sha256=14424b1514fc10a8a2352710234869c9af86a9223b582c3767b7512ec038f979" data-dist-info-metadata="sha256=72d667b4f0f35bec11f5cff20d9cfe0b778089b1723502237f896d38ac066af0" data-core-metadata="sha256=72d667b4f0f35bec11f5cff20d9cfe0b778089b1723502237f896d38ac066af0" data-upload-time="2026-10-28T13:24:14Z">torch-2.15.0+cu132-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu134/torch-2.15.0%2Bcu134-cp312-cp312-win_amd64.whl#sha256=b1b53cdacdaf3ff4cf77056fb821d1a795c0306b0f80fc28539c77a6f9664c96" data-dist-info-metadata="sha256=11fe5ce3f4c51a97e91cfb6a6aab494b7b5515e4432e1a9cedab4d816edb5446" data-core-metadata="sha256=11fe5ce3f4c51a97e91cfb6a6aab494b7b5515e4432e1a9cedab4d816edb5446" data-upload-time="2026-10-28T17:23:37Z">torch-2.15.0+cu134-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/xpu/torch-2.6.0%2Bxpu-cp312-cp312-win_amd64.whl#sha256=16e31709ce8c9038ffa1f1c0cd4d7a45c93db2d3ff7881a2aedc6dcffb9046fc" data-dist-info-metadata="sha256=9cd657ca03b1577dc1da59ffbf8520754f03e26cf43f2813ac8dbc94fa61c899" data-core-metadata="sha256=9cd657ca03b1577dc1da59ffbf8520754f03e26cf43f2813ac8dbc94fa61c899" data-upload-time="2025-01-30T19:48:57Z">torch-2.6.0+xpu-cp312-cp312-win_amd64.whl</a>',
    # Another Python and another platform: never a choice for a cp312 win_amd64 venv.
    '<a href="https://download-r2.pytorch.org/whl/cu132/torch-2.15.0%2Bcu132-cp311-cp311-win_amd64.whl#sha256=6a8508e286b91dfd4cd47a1063f62d8d303e7178426ffbff79f074ca822fd926" data-dist-info-metadata="sha256=72d667b4f0f35bec11f5cff20d9cfe0b778089b1723502237f896d38ac066af0" data-core-metadata="sha256=72d667b4f0f35bec11f5cff20d9cfe0b778089b1723502237f896d38ac066af0" data-upload-time="2026-10-28T13:22:06Z">torch-2.15.0+cu132-cp311-cp311-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu132/torch-2.15.0%2Bcu132-cp312-cp312-manylinux_2_28_aarch64.whl#sha256=b72cf81b4700684763b9439416b6cb70c0c1f1ded371a16add93349e45d81019" data-dist-info-metadata="sha256=ecb0de3698952005c420642c209df7de22918e283e4df66aa1942bc1fd389e90" data-core-metadata="sha256=ecb0de3698952005c420642c209df7de22918e283e4df66aa1942bc1fd389e90" data-upload-time="2026-10-28T13:23:00Z">torch-2.15.0+cu132-cp312-cp312-manylinux_2_28_aarch64.whl</a>',
]

TORCHAUDIO_LINES = [
    '<a href="https://download-r2.pytorch.org/whl/cpu/torchaudio-2.6.0%2Bcpu-cp312-cp312-win_amd64.whl#sha256=75266c25d394bb5d70f83a38b1b4d858c074a767c18f7ff87443bdf193c1b236" data-dist-info-metadata="sha256=2a4ad1d773726888a4dc7e48aa019e6bb64b4ff80a72ee0b28dada63f940f618" data-core-metadata="sha256=2a4ad1d773726888a4dc7e48aa019e6bb64b4ff80a72ee0b28dada63f940f618" data-upload-time="2025-01-30T00:40:01Z">torchaudio-2.6.0+cpu-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu124/torchaudio-2.6.0%2Bcu124-cp312-cp312-win_amd64.whl#sha256=004ff6bcee0ac78747253c09db67d281add4308a9b87a7bf1769da5914998639" data-dist-info-metadata="sha256=f65214e6fb4490f59e3412f41edb89c46221f4dea278946a93fef59e9604ea94" data-core-metadata="sha256=f65214e6fb4490f59e3412f41edb89c46221f4dea278946a93fef59e9604ea94" data-upload-time="2025-01-30T01:04:24Z">torchaudio-2.6.0+cu124-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu126/torchaudio-2.6.0%2Bcu126-cp312-cp312-win_amd64.whl#sha256=144b286d2f6195ba8d75ed1a568bddd718d032d54d1bf94940d47730c6321a0b" data-dist-info-metadata="sha256=6b6d6660f7dae963f77de25d467bf8d0c3dc077ec53abae9bf1ec2f474263fc4" data-core-metadata="sha256=6b6d6660f7dae963f77de25d467bf8d0c3dc077ec53abae9bf1ec2f474263fc4" data-upload-time="2025-01-30T01:36:52Z">torchaudio-2.6.0+cu126-cp312-cp312-win_amd64.whl</a>',
    '<a href="https://download-r2.pytorch.org/whl/cu130/torchaudio-2.11.0%2Bcu130-cp312-cp312-win_amd64.whl#sha256=f74949f9ace1e4a6cf9468bdb3211b9cfa0af6ea348125471ac71c8621d6c77d" data-dist-info-metadata="sha256=3a1f44dc72be50a9c8977a515fd7e1d5858f9605dddeb71ae860a90583c5ae49" data-core-metadata="sha256=3a1f44dc72be50a9c8977a515fd7e1d5858f9605dddeb71ae860a90583c5ae49" data-upload-time="2026-03-23T15:50:26Z">torchaudio-2.11.0+cu130-cp312-cp312-win_amd64.whl</a>',
]


def page(lines):
    """An index page the way the server sends it: one anchor per line."""
    return ('<!DOCTYPE html>\n<html>\n<body>\n<h1>Links for torch</h1>\n'
            + '<br/>\n'.join(lines) + '<br/>\n</body>\n</html>\n')


def url_of(lines, filename):
    """The href of the line whose link text is ``filename``."""
    for line in lines:
        if line.endswith('>' + filename + '</a>'):
            return line.split('href="', 1)[1].split('"', 1)[0]
    raise KeyError(filename)
