"""DSP1000P firmware 2.0: build it from the reader's own stock Behringer DSP1000P (Virtualizer Pro) REV 1.0a EPROM.

Firmware 2.0 is the stock REV 1.0a program plus our own additions: a SysEx monitor (peek / poke / call over IRAM,
code, the EEPROM and the DSP's coefficients), a meter stream, tempo sync of every delay to MIDI clock (with half /
double time and a tempo view), synced LFO rates, a beat light, freeze on CC 64, tempo by CC 31 and tap tempo. The
power-on version display (EFFECT held) shows "2.0". Write-up:
https://github.com/jonnosan/jtx-undocumented-midi-details/blob/main/dsp1000p/firmware-2.0.md .

This module holds only our bytes: the runs below are new code in space the stock program leaves zero, and the
3-byte jumps at the hook sites. It needs your own read of the REV 1.0a EPROM, refuses anything else, and checks its
own result. No Behringer code is distributed here.

The board crosses EPROM data lines D3 and D4, so the chip holds every byte with bits 3 and 4 exchanged. A read
straight off the chip is "scrambled"; the CPU sees the "plain" image. `build_image` takes either, a 32 KB 27C256
read or a 64 KB read whose halves are the same, and returns the image to burn (scrambled), 32 KB, or 64 KB with
2.0 in both halves (`double=True`) for a 27C512 in the 28-pin socket.
"""

import hashlib

SIZE = 0x8000
STOCK_PLAIN_SHA256 = "5d110c465c5845a90e4f76900cb6d9c8007db6078e375a9329470c9910058715"   # REV 1.0a, as the CPU sees it
RESULT_PLAIN_SHA256 = "28dda6fbf209d2cd16392409f06465fef5da7ec37444e2f76fe5417ce62398af"  # 2.0, as the CPU sees it
RESULT_CHIP_SHA256 = "72092c412d0f3baffbb4bd97eb8f52d016fdb8949e5b44658932554ad8a95e38"   # 2.0, as burned (32 KB)

# (plain address, new bytes). Every byte these runs cover that is not one of our own is 0x00 in stock; build_image
# checks that the stock bytes are the ones expected before it writes (hook sites by the stock image's hash).
PATCH = [
    (0x08F5, "676f"),
    (0x1234, "126c43"),
    (0x1473, "02638000"),
    (0x159F, "06"),
    (0x17B5, "6bcd"),
    (0x17F3, "07"),
    (0x17F9, "06"),
    (0x180C, "026a2c0000"),
    (0x181B, "026a2c0000"),
    (0x1824, "6a46"),
    (0x1837, "6a46"),
    (0x18AB, "12739b"),
    (0x18D7, "126655"),
    (0x1996, "667a"),
    (0x1A09, "0266bb"),
    (0x1D30, "0269a8"),
    (0x1DF3, "24"),
    (0x1F2D, "24"),
    (0x1F36, "de"),
    (0x1F5B, "0a"),
    (0x1F64, "f8"),
    (0x2196, "6b40"),
    (0x222F, "6b46"),
    (0x25BF, "6b4c"),
    (0x273E, "6b52"),
    (0x2842, "126b3a0000"),
    (0x32F1, "0272e6"),
    (0x3301, "0272f4"),
    (0x4965, "026969"),
    (0x4B0A, "02691b"),
    (0x4B1E, "0268fe"),
    (0x4B76, "02695b"),
    (0x5406, "026984"),
    (0x6380, ("b4f703021477e561b448028003021435756c05e56c121b24b4f702800c056ce56cb410ef7d01021435740071d4f564b4"
              "000571d9026459b401030264c0b4020302650cb403030265efb40403026ab671d902644a2404021b24e56c04021b2df5"
              "6971d4f566e5690471d4f56b13e56692e7f566e56bc313f567e569240271d4030354c0426722c000c005c0f0121b38d0"
              "f0d005d0002274f09106e556540f91067407910674089106e5644440810674f78106e566547f9106e56633e56733547f"
              "9106e567232354038106e56475643fc0e09116d0e09106812e9116740291067400910674009106e5cc000065cc24ffe4"
              "33301002440230000244049106812ee565b40004a866e622b40109856682856783e49322b4020e856682856783c00512"
              "2de4d00522b1dcc002121e9fd002e56654032460f8e6220566e5667002056722740171d4f565740271df740571d4f568"
              "71d9e565c394045007e568c39441400302644a9116e56591069132e5689106856869e5696014917ff56ac4540f9106e5"
              "6a540f910691b7d569ec812e740171d4f565740271df740571d4f56be56cc3940af5686013c39405500ee565601dc394"
              "045005e565b4010571d902644ab4030be568b404f3e566540370ed756900e569240671d4f56ae56b13f56be56a92e7f5"
              "6ae5692460f8a66a0569e569b568df71d9e565b40307b1dc1262d78036c066c067756900e5692460f8e6c0e0e5657007"
              "d0e0a866f6800fd0e0856682856783c005122dc9d00591b70569e569b568d5d067d0669116e56591069132c066c06775"
              "6a00856869917f256af56a91b7d569f5d067d066e56a547f9106812ee5660303543ff5f0e567030354c045f0f5f02274"
              "0171df740471d4f56b740571d4f56ae56b13e56a92e7f56a740671d4f569e56b0313e56992e7f56971d9742cc0e07466"
              "c0e0c066c067e56a8569f022f56a85f0697564039116e56933e492e1f56be56a33e56b92e09106e56a547f9106e56954"
              "7f9106812ef44529b41c07c213d206e48011b41e092013f5d213d21480efc206600122158115810218e01219a775c804"
              "78f6760008b800fa9003ec122de4b404004001e478f5f612707f9003ed122de4f99003ee122de478f8a60108f624e350"
              "0424655005763d1876092220e303021a0cc0d0c0f075d000c000b4f8028003026757d202e5cd85ccf0b5cdf678f62000"
              "15a6f008f675210078fa7600087600087600d2008070c0e0e5f0c396a6f0f5f008d0e0c0e096c6d0e0c6c0e078fae625"
              "f0f608d0e036f608e63400f60521e521b4184375210075f00578fcc3e613f618e613f618e613f6d5f0ef78fce6760070"
              "0d18e678fef678fae678fdf6d20178fa7600087600800fb4fa028008b4fb028003b4fc02c200d000d0f0d0d0021a0230"
              "0207c202852a23800e30000be52ac3952324fe5002c2001001028041c2af78fd8618088619d2af78f8e518c396f51a08"
              "e51996f51b500be4c3951af51ae4951bf51be51b7008e6c313c3951a500f78f8a61808a619d2073010031267fc300720"
              "20001de52ac3952324ec5014c20778f8e69003ed122dc978f9e69003ee122dc9127994126a58126ae002118512680a12"
              "7300500574010272f422e55eb40a028003b40b06124aec024afbb41403024983b415030255a5b41c03025406b41d0302"
              "540624e25003024b67221268bb23906b9fc0e093f51dd0e00493c0e078f88618088619751a00126896d0e01268610270"
              "97f51c751b0075f0181268804007c3951c40098003c3951cf51b0518d5f0ea22c3e51833f518e51933f519e51a33f51a"
              "e51b33f51b22e518851df0a4f51885f01be519851df0a4251bf519e435f0f51ce51a851df0a4251cf51a22b40e004002"
              "740d22c0e0600be51a700de51920e708801ae51a54fc6014c3e51a13f51ae51913f519e51813f518d0e080d7d0e02275"
              "6000851a618519628518630262d720100878b6124b4c024b2312691175f04b80de78b6e612683ae40268c320100878bb"
              "124b4c024b0f78b6e612683a78b5e614b41c004001e475f00784e5f023906bbfc0e093f51d126896d0e00493126861e4"
              "1268c3431a0475f04c809478bb201004e6024b7912691380ea78bb201004e602496812691375f04b1268ef43610475f0"
              "4c0262d778b6201004e6025409e612683a74011268c385196085186175620075630075f07b0262d73003012230105bc0"
              "e0e534b4b50c127300504dd0e01273068031906bdbb4b6028006b4bb3b906bdf126a134019e582b4df2e906be3126a13"
              "5026d0e07544ff7545bf7546bf22d0e01268bb75f003a4906b6f7844c0e093f6d0e00408b847f522d0e0206503021d33"
              "021d84e55e14c0e0030303540393c5f0d0e0540704c5f013d5f0fc22e53db405067534f50208f4400675345d0208f424"
              "58f5340208f4122faa78f5e69003ec122dc912707f0267fc300658d20378f9e6c313f51d18e6132438f518e51d349cf5"
              "19e4341cf51a75f00078f8e518c396f51808e51996f519e51a9400f51a400405f080e6e5f075f06484c2d1121ce1f544"
              "e5f075f00a84121ce8f545e5f0121ce8f54622c2032274011263d4f5691263d9e569b40400400302644a906adc9378ff"
              "f6126416e56912640602642e0010204078ffe6600f55156003c20522200505d2050214eb22")),
    (0x6B3A, ("7d0d743580167df8740a80107de27420800a7dac745680047de17421c0e078207466f27810121e33ddfbd0e0fd121e24"
              "ddfb021e1efff982ff8087fff902ffff80ff9987ffff00ffff99ffa487ffff19ffffa4ffff24fffff9ffff79ffa483ff"
              "9983ff808303080306091003040606090803020c060904060209020c0212021802300260020101030402030102040303"
              "02020111a702a304c6048c0292048703a100031018000008e00003")),
    (0x6BE9, "cece"),
    (0x6C43, ("b40b004019b40b05126c628010b42c0de51920e605126d888003126c88c322200022e519243c75183875199c751a1c12"
              "686178f8a61808a619d207852a233010030267fc22200453e55e1270b94049b41e00503675f004b40a02800bb4140280"
              "06b40b3775f005d204c0f075f001126cdf75f002126cdfd0f0c0f0126cebd0f0c3740c95f0f5f0026cebd20475f00212"
              "6cdf75f008026ceb0270ca22e4f560f561f562f5630262d775607f74fff561f562f5630262d7")),
    (0x6D88, "10040122e55e1270b950030272e6126197e55eb40a06124c61024c57b40b06124c43024c39b41403024905024c57"),
    (0x707F, ("78f5e6c210c211c212600cd210b40202d211b40302d2122220110b20120b2220110720120122026880c3e51a13f51ae5"
              "1913f519e51813f51822b415028008b41c028003b41d02d322c322d20475f088126cdf75f089126cdf75f087026ceb")),
    (0x72E6, ("c2041272ee027311e55e140232f41272fa02731114c333023304906be7026a13b4110040027410f42411223010401273"
              "00503b78b5e612730623c0e0127355d0e0c0e004906b9f93f51d126896d0e0906b9f9312686112709ee55e75f00eb415"
              "004008b41e00500375f0590268ef2274fff518f519f51af51be4f51cf51d78f8861e08861f75f020126880e51c33f51c"
              "e51d33f51d400be51cc3951ee51d951f400fe51cc3951ef51ce51d951ff51d0518d5f0d422b9460f30000cc0e0e52124"
              "fdd0e040026480204007158115810218b922751dfb12689678fce630e503027cdc232323126861e51924e3501278f8a6"
              "1808a619d207852a233010030267fc22")),
    (0x7994, ("10140122200035a915e52afae9b515f778fac3e996f5f008ea96a60218a601b40600501578fc0678f6c3e996f51808ea"
              "96f519751a000273b8027cdc22")),
    (0x7CDC, "78f6a60108a60278fc760022"),
]


class FirmwareError(ValueError):
    pass


def swap_d3_d4(data: bytes) -> bytes:
    """Exchange bits 3 and 4 of every byte (the board's crossed data lines); its own inverse."""
    t = bytes((b & 0xE7) | ((b & 0x08) << 1) | ((b & 0x10) >> 1) for b in range(256))
    return bytes(data).translate(t)


def _plain_stock(stock: bytes) -> bytes:
    if len(stock) == 2 * SIZE:
        if stock[:SIZE] != stock[SIZE:]:
            raise FirmwareError("a 64 KB read whose halves differ: read the 27C256 as a 27C256 (32 KB)")
        stock = stock[:SIZE]
    if len(stock) != SIZE:
        raise FirmwareError(f"expected a 32 KB (or doubled 64 KB) EPROM read, got {len(stock)} bytes")
    for img in (swap_d3_d4(stock), stock):        # straight off the chip, or already unscrambled
        if hashlib.sha256(img).hexdigest() == STOCK_PLAIN_SHA256:
            return img
    raise FirmwareError("this is not the stock DSP1000P REV 1.0a EPROM (its SHA-256 differs either way)")


def build_plain(stock: bytes) -> bytes:
    """The 2.0 image as the CPU sees it (32 KB), for a stock read in any of the forms `build_image` takes."""
    img = bytearray(_plain_stock(stock))
    for addr, new in PATCH:
        b = bytes.fromhex(new)
        img[addr:addr + len(b)] = b
    if hashlib.sha256(img).hexdigest() != RESULT_PLAIN_SHA256:
        raise FirmwareError("internal error: the result is not the expected 2.0 image")
    return bytes(img)


def build_image(stock: bytes, double: bool = False) -> bytes:
    """The image to burn: 2.0 with D3/D4 exchanged, 32 KB (27C256) or, with `double`, 64 KB (27C512, both halves)."""
    chip = swap_d3_d4(build_plain(stock))
    assert hashlib.sha256(chip).hexdigest() == RESULT_CHIP_SHA256
    return chip * 2 if double else chip


def build_file(stock_path: str, out_path: str, double: bool = False) -> int:
    """Read a stock EPROM read, write the image to burn, return its length."""
    with open(stock_path, "rb") as f:
        img = build_image(f.read(), double)
    with open(out_path, "wb") as f:
        f.write(img)
    return len(img)


FLASH_HELP = """\
Burning DSP1000P firmware 2.0 (reversible: keep the original EPROM, it is your way back):
  1. Read your stock chip (the 27C256 under the label, in a 28-pin socket) and keep the read and the chip.
  2. Build: `jtx-remote dsp1000p flash STOCK.bin OUT.bin` (32 KB, for a 27C256) or with `--27c512` (64 KB, 2.0 in
     both halves, so pin 1 = A15 can sit at either level). The image is already D3/D4-exchanged for this board.
  3. Burn a blank (or erased) 27C256 / 27C512, read it back and compare with OUT.bin byte for byte.
  4. Power off, unplug, fit the new chip (notch to the same side), power on holding EFFECT: the display shows 2.0.
  5. Check over MIDI: `jtx-remote --port NAME dsp1000p ping` (MIDI channel set to a number, not "-": channel "-"
     silences all SysEx).
To revert, fit the original chip. The unit's presets and settings live in its EEPROM and are untouched; 2.0 keeps
its own settings in three EEPROM bytes the stock program does not use (0x3EC-0x3EE)."""
