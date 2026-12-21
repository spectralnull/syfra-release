"""Exact pre-mining OCC V1 source equivalents, only for the unchanged explicit-period branch."""
PAIRS = {
    "factory.occ_research": ("f7497c9bbfb606d716af1280c9fcfe9d39fb0363a2cc3c4856560981bcda60cc",
                              "089925c45449129f4337998add875439f322dc329e6a09f54bd03dd5df4df666"),
    "factory.stop_and_reverse": ("087da6beac3a89803cb17aca1c26477a70e7716d006eeed1e0f7349957e80b39",
                                  "df18615f28b905f3ea2b1ed95e4588d23054298dce01d1f38f31d8b67de59ebd"),
    "factory/campaign.py": ("c51e2c8962aec426bf58bd3e4c1cc8fbe3dfe7cc6b1419c72945ed2d962c2587",
                             "5a285f2df075d27d84a118fca50531e10c243fda788de4e2b17a5951fc811c70"),
    "factory/prepare_research.py": ("97cea535e595ba3fe635abfd44c6a5c118212597de33712f0d4081819b9b50e1",
                                     "e3237d0378343e63679b2b639914f79f335040f07a5e725b4b5c821bb6ab7e7c"),
    "monitor/occ_market.py": ("bd341465c650f9628fc5c5ed9047d872cc27ffe062788b2af92cd401e6885d90",
                               "b11899da01ff211fbaf3c597c687126415f080aca7db01b7644035aaaec4909c"),
    "monitor/paper.py": ("08cbfd061425dff6da0b26b2adc5c27c20dbde2066e00bb4e8ef46e29e554f82",
                          "e0d3a64ab78c53d97e79c7f7ed926a66156aac890c15b621915bc3aac20a6cc7"),
    "ops/control.py": ("f86b6e521b2d9c3963472408733afce6e2a65e4703c24c4966a93afcc369c43b",
                        "40dc365b414006ec658404432c1249ca7981657766592a0a3381b0f53b1bb484"),
    "position_producers.py": ("d46f2c2cb7ad8f1fd580a6743af3044c42dd76a89b4cfe5a7e7960abbdaa7c4f",
                               "4164f11f7fedc06608c0136e51fb922e278e44e8845399b9a027e625ee5ae690"),
    "research_profile.py": ("1db548765d1d833c5c5e09d8029fa800515644eedba46794edc5b882e2ebb052",
                             "d1a7d0e46eefc9fd4c89481dd5c14c8bf61e565523854e8d997c916fe7914cb7"),
}


def prior_sources(sources):
    prior = sources.copy()
    for key,(new,old) in PAIRS.items():
        if key in prior:
            if prior[key]!=new:
                return None
            prior[key]=old
    return prior
