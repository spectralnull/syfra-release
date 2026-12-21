"""Exact source pairs for OCC before native composition, never valid for composed strategies."""
PAIRS = {
    "factory/campaign.py": ("b18882e5e5df44598e0a4f1af91743338b750f2b46a918d49858b60f95e4b348",
                             "c51e2c8962aec426bf58bd3e4c1cc8fbe3dfe7cc6b1419c72945ed2d962c2587"),
    "factory/occ_mining.py": ("9df19e79ed370c72de62df77c784d6e60d8e162b7a846291871fa5fefdc28274",
                               "c9ab81c9ad11ed94086aac6f4283e4d1212f60693a0b92b7558d84e8f1937121"),
    "factory.occ_research": ("b72d42b900aedb64ead00e9e8722398766b0846d9fae076108361345b5e73a84",
                              "f7497c9bbfb606d716af1280c9fcfe9d39fb0363a2cc3c4856560981bcda60cc"),
    "factory/prepare_research.py": ("cf8e9187d61101850ec85057fc4f03bbd8593be322611d36aa2a4b056db5517f",
                                     "97cea535e595ba3fe635abfd44c6a5c118212597de33712f0d4081819b9b50e1"),
    "factory.stop_and_reverse": ("5789e42cfd939a9fd6cee184acfd724b1a60a479f7726c924c44d45f853cc34f",
                                  "087da6beac3a89803cb17aca1c26477a70e7716d006eeed1e0f7349957e80b39"),
    "monitor/market.py": ("a23dfdb000eb6f5f729936daa6959143fcded3b53371451326324e5f0958697b",
                           "f2da677e9c3973215f3861e15079e27dd1ecf9bf964f5dd2f2a4484ac6f4a5be"),
    "monitor/paper.py": ("018d85ac2cdb997fc699280f6e0c38adf66a6a56e4b3117bb4f17d565cd3be35",
                          "08cbfd061425dff6da0b26b2adc5c27c20dbde2066e00bb4e8ef46e29e554f82"),
    "monitor/paper_orders.py": ("28f1bad02de93c53218610f997a526bb0e6eec6adf0eeaddb664eb84966b51bb",
                                 "e8bb1d9d2dd03bdd62a465e3613951d240274524401be42fdfa0696de64647d3"),
    "monitor/stop_and_reverse.py": ("3288055314c9f46ecee785bf08c620ea8751adfdf03e6fe2f5ec2f03c5ef9dae",
                                     "09ffddebbe198cd8b6474a3a4271f0f42fcd6669d2d055920ad0d8682913712e"),
    "ops/control.py": ("131bba995610f90490bfdee781189c31548799a26de36a4c042c608cd5c05f8a",
                        "f86b6e521b2d9c3963472408733afce6e2a65e4703c24c4966a93afcc369c43b"),
    "parametric.py": ("1c8bf610fed73a87733f14de0966d620596d21e4527184591f947f07656d256b",
                       "a128249acd20f3a43d5bfbe51d392b7a63a98408bb90ad8935a7b70d0f00b504"),
    "position_policy.py": ("dec91fcbcf9cb30f25fc9bdd80cfefeb213b45c0e7a0490ddfe32033fc628dea",
                            "803e3bc012ed8e59f95b69e29400b1f2b7f2a39eb1f099bd3e6fdf64e897e38b"),
    "position_producers.py": ("c78a43f258c504c9769764ace7ae8a7e0a6ae5fa612aa7b1dfc2356dea9abbcd",
                               "d46f2c2cb7ad8f1fd580a6743af3044c42dd76a89b4cfe5a7e7960abbdaa7c4f"),
    "research_profile.py": ("828901ae89b2bf9a20d2eee5ede73ae70561bcfff7f02acf62a0d0c7f3c78750",
                             "1db548765d1d833c5c5e09d8029fa800515644eedba46794edc5b882e2ebb052"),
}


def compatible_sources(sources,mining):
    from mining_compat import prior_sources
    from whatif_compat import prior
    legacy = prior(sources)
    if legacy:
        yield legacy
    previous = (legacy or sources).copy()
    for key,(new,old) in PAIRS.items():
        if key in previous:
            if previous[key]!=new:
                return
            previous[key] = old
    yield previous
    if not mining:
        legacy = prior_sources(previous)
        if legacy:
            yield legacy
