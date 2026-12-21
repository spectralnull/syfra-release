"""Exact pre-ROI sources for old receipts. Never applicable to an ROI strategy."""
V6_KERNELS = {
    "4e5f059c9119951303676ea554a43bb999d191a6c0ac889defc9bc3d5f83dab0": "b753d87c08626329748129d710fb80292b0ce3ae85d4c749cab73c40917f8702",
    "abe4fa6c11f6e8bad978139204f62fe4a36701aba9569ad2e1935fca7e69fd7f": "b4d42f01a54d2ae1b7c639f44072f1a270fc719a3c82a99e9bb83823ce24b51c"
}
PAIRS = {
    "factory/occ_research.py": [
        "823543624c9ee67a018989e0057303236bba7a8e3a7cf63cade2d68e71d8f2cd",
        "9db510f33c7ebd2b35d8e05edec65dc370e3df4f3fcd46f1e8da0ff346725bc9"
    ],
    "factory/stop_and_reverse.py": [
        "2a387c1d28b31a8625b673b353d0d714ff3b386df5aa7feb97c2b3298725e4c7",
        "5789e42cfd939a9fd6cee184acfd724b1a60a479f7726c924c44d45f853cc34f"
    ],
    "research_profile.py": [
        "6c75e35bedfd576bd38c539297068841f2429c914ef94518637f87be649e7be5",
        "bd63df0c66f998999fecbb1df2fbe7143478382cc0a0455495a8dae6b1a8aae7"
    ],
    "monitor/paper_orders.py": [
        "5824956cb66629cd8cb6445ade9d64be97d575368dfda1fb8f271c6898a9104e",
        "28f1bad02de93c53218610f997a526bb0e6eec6adf0eeaddb664eb84966b51bb"
    ],
    "monitor/paper.py": [
        "f641372ee0f4b88511deea3c9b310c6eaeb7b96cbe0913203c9f3cc6a3c2c239",
        "7ac4d305d2e9ab9cd98c9e900a11de83613beaac73518a3f5e04ae6bd1839d38"
    ],
    "ops/control.py": [
        "3286cfe64432c4adad6e3c286d20aff02ea2d9feec2a14743649316a3413a3b3",
        "113902f69ac2c1d77b621bcf953205f96164044a9b616e189b01200b0e28538c"
    ],
    "position_producers.py": [
        "adfa55487a4012242bd813c2c5d3ab2533f37977ad38d17c75394c75a3bb8803",
        "00e303835a968278ac6ac9209b211e8c8e03352ebae16e46477b73df8e263d7a"
    ],
    "factory/campaign.py": [
        "d07bde88113ef6ff0b0ac2d7ee6d533bc749453e7f98f5fdb13b15ba15e3753b",
        "e83279a357b71068df71cb08e0b3be9af3eccbdd4b74a70583537811e7fd4bfd"
    ],
    "factory/prepare_research.py": [
        "222ee7da65cd9fe0962359351f198dcd35a2a5a72641083a01f567afec3d81cd",
        "a92fc26fed799e873be972e57eeaccb4144f7a23bd60d94eac66e339a125ce44"
    ],
    "factory/occ_mining.py": [
        "84d6f00a49964e9935d20dd4d7be94df4c91723d0043fb8ef852a3ee5e73a389",
        "1f60d1be2fa6c3c3fd6849671f561931e750b43d32e00c2c0b9f00b68f2a1f39"
    ],
    "factory/native_research.py": [
        "8e01c6247f8e4ddec0ef44564ecad3a6fb4a4e4254fbf272d28000390ca7a633",
        "83df32c35845529e6c077ac8e36029eb2acfb268354d17dc3e6f0990dd461a31"
    ],
    "factory.occ_research": [
        "823543624c9ee67a018989e0057303236bba7a8e3a7cf63cade2d68e71d8f2cd",
        "9db510f33c7ebd2b35d8e05edec65dc370e3df4f3fcd46f1e8da0ff346725bc9"
    ],
    "factory.stop_and_reverse": [
        "2a387c1d28b31a8625b673b353d0d714ff3b386df5aa7feb97c2b3298725e4c7",
        "5789e42cfd939a9fd6cee184acfd724b1a60a479f7726c924c44d45f853cc34f"
    ]
}


# Exact revisions before the destination gate. These producers never emit
# destination event tapes. Preserve their signed model receipts only.
DESTINATION = {
    "factory/campaign.py": [
        "da0eb6f4e7d2de5cf6862208992184133b7dd711c41f878b23aeae7f8bda845f",
        "d07bde88113ef6ff0b0ac2d7ee6d533bc749453e7f98f5fdb13b15ba15e3753b"
    ],
    "ops/control.py": [
        "38d99dccfaa355d560397296a8cad23a9a914edf1317622fa8920a1e62704d3e",
        "3286cfe64432c4adad6e3c286d20aff02ea2d9feec2a14743649316a3413a3b3"
    ],
    "monitor/paper.py": [
        "e929f15aadc941becbd7d8e0024d9772047a9cc13a1086b7abaf4cb742803ebc",
        "f641372ee0f4b88511deea3c9b310c6eaeb7b96cbe0913203c9f3cc6a3c2c239"
    ],
    "research_profile.py": [
        "7d7ca36846a1826687f312aa81b2a486cf4271b4a503042d44d0413c8bb88a0e",
        "6c75e35bedfd576bd38c539297068841f2429c914ef94518637f87be649e7be5"
    ],
    "factory/native_research.py": [
        "26abd9b3f55b90bfa15d715973ef5c70a5d24fe1515e57c0500c86ddac09a07a",
        "8e01c6247f8e4ddec0ef44564ecad3a6fb4a4e4254fbf272d28000390ca7a633"
    ],
    "factory/occ_research.py": [
        "13b277be375d2f7b41c466b5d9397b5d7933196c58df6d1240780191449503de",
        "823543624c9ee67a018989e0057303236bba7a8e3a7cf63cade2d68e71d8f2cd"
    ],
    "position_producers.py": [
        "5906bb310cc169dc5b8524fdae4a3ac34e4b913e1d4805380b45dd895259e9cf",
        "adfa55487a4012242bd813c2c5d3ab2533f37977ad38d17c75394c75a3bb8803"
    ],
    "factory/prepare_research.py": [
        "d38526956262b8cf0a3dd094e6184b32b01bc2dd654473b3886e008d11b19b68",
        "222ee7da65cd9fe0962359351f198dcd35a2a5a72641083a01f567afec3d81cd"
    ],
    "factory.occ_research": [
        "13b277be375d2f7b41c466b5d9397b5d7933196c58df6d1240780191449503de",
        "823543624c9ee67a018989e0057303236bba7a8e3a7cf63cade2d68e71d8f2cd"
    ]
}


def before_destination(current):
    old = current.copy()
    for name in DESTINATION.keys() & current.keys():
        expected, previous = DESTINATION[name]
        if current[name] != expected:
            return None
        old[name] = previous
    return old if old != current else None


def previous_sources(current):
    current = before_destination(current) or current
    old = current.copy()
    for name in PAIRS.keys() & current.keys():
        expected, previous = PAIRS[name]
        if current[name] != expected:
            return None
        old[name] = previous
    return old if old != current else None
