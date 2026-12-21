"""Reviewed SHA256 pairs only for historical profiles without WhatIf."""
SOURCES = {
    "factory/campaign.py": [
        "e83279a357b71068df71cb08e0b3be9af3eccbdd4b74a70583537811e7fd4bfd",
        "b18882e5e5df44598e0a4f1af91743338b750f2b46a918d49858b60f95e4b348"
    ],
    "ledger": [
        "66b668c0eb5a680b8b089c3fec1a9d4c7016a42b030bbe65b0d171265eb19d4f",
        "a2fad5709a25361cb92868e1a54433a6029a2d7001ae3ca6eff8639ac3db049e"
    ],
    "factory/mining.py": [
        "49ba2bd00252750e9e0185f32ec14fa1f2b923e844704bfc0c4853990ca19bac",
        "ef2904426b59cf5724e9f8c0239ea589b85a6cef57d9ef8d562a6763802613df"
    ],
    "factory/native_research.py": [
        "83df32c35845529e6c077ac8e36029eb2acfb268354d17dc3e6f0990dd461a31",
        "a5f19505cc838417084df2257e46b794130b0c45dc0777ae12b27ae64a0bf047"
    ],
    "factory/occ_mining.py": [
        "1f60d1be2fa6c3c3fd6849671f561931e750b43d32e00c2c0b9f00b68f2a1f39",
        "9df19e79ed370c72de62df77c784d6e60d8e162b7a846291871fa5fefdc28274"
    ],
    "factory.occ_research": [
        "9db510f33c7ebd2b35d8e05edec65dc370e3df4f3fcd46f1e8da0ff346725bc9",
        "b72d42b900aedb64ead00e9e8722398766b0846d9fae076108361345b5e73a84"
    ],
    "factory/prepare_research.py": [
        "a92fc26fed799e873be972e57eeaccb4144f7a23bd60d94eac66e339a125ce44",
        "cf8e9187d61101850ec85057fc4f03bbd8593be322611d36aa2a4b056db5517f"
    ],
    "factory/v6_report.py": [
        "0ea7ec29cb54ec7642f091d8e416939bbcbd60dfecb72d39d1511a75647f59a6",
        "fd35511d5900a6aa75e6250c281a0172c88cb7d77909112662ca9966174f0afb"
    ],
    "monitor/paper.py": [
        "4c28547151b72b0b098173ad2fac7789a04524d8c9488a81a1f5a1bad9a6377f",
        "018d85ac2cdb997fc699280f6e0c38adf66a6a56e4b3117bb4f17d565cd3be35"
    ],
    "ops/control.py": [
        "113902f69ac2c1d77b621bcf953205f96164044a9b616e189b01200b0e28538c",
        "131bba995610f90490bfdee781189c31548799a26de36a4c042c608cd5c05f8a"
    ],
    "ops/control_state.py": [
        "9e8bc61997547e17e65caf00788d2f2303d88a441a434e279365dc61256bd63c",
        "6534cbf1100c7276d67f9e062796887518d43b94113c63fcf87f85447c9d7501"
    ],
    "position_producers.py": [
        "00e303835a968278ac6ac9209b211e8c8e03352ebae16e46477b73df8e263d7a",
        "c78a43f258c504c9769764ace7ae8a7e0a6ae5fa612aa7b1dfc2356dea9abbcd"
    ],
    "research_profile.py": [
        "bd63df0c66f998999fecbb1df2fbe7143478382cc0a0455495a8dae6b1a8aae7",
        "828901ae89b2bf9a20d2eee5ede73ae70561bcfff7f02acf62a0d0c7f3c78750"
    ],
    "factory/ledger.py": [
        "66b668c0eb5a680b8b089c3fec1a9d4c7016a42b030bbe65b0d171265eb19d4f",
        "a2fad5709a25361cb92868e1a54433a6029a2d7001ae3ca6eff8639ac3db049e"
    ]
}
KERNELS = {
    "b753d87c08626329748129d710fb80292b0ce3ae85d4c749cab73c40917f8702": "6e0b2bded5238884fb32995a6fa7773b7dadf84fefae402d7aa8abd1399ed80c",
    "b4d42f01a54d2ae1b7c639f44072f1a270fc719a3c82a99e9bb83823ce24b51c": "a191dd822c972e1fc8e7f037a8087f9f8c8138d5e5e1d3dc967cf5e48295fa28",
    "c32e5f55f9dfd1fba888f6e6a040888d755d74a5d971727219f40d7242ad7b9d": "cbde56a171529ca99d16db943db60869ae58a5d8fd815bf0c51987b075d68857",
    "2b549ce851e200fad9322d2c44eda05cd208ce75813fd8c2d6e781483df42330": "3711b948de0ba363c0f397b0079e5b2d43bf4b9aa2d6b448629c40441e33142b",
    "2a29fbf87abe1b922fc6fc30fbfe3af6f840c856c4446355f32f3a1191d111a2": "0f7a4d6283f23b6208f018c941220b01d9d3621b1b0dc267fe659e43292190c4"
}


def prior(current):
    previous = dict(current)
    for key in SOURCES.keys() & current.keys():
        expected, old = SOURCES[key]
        if current[key] != expected:
            return None
        previous[key] = old
    return previous if previous != current else None


def original_kernel(value):
    return KERNELS.get(value,value)
