"""m2ts から読んだ映像・音声・多重化の値が、BD の決まりと clpi / mpls に合うことを確かめる。

拠り所にした規格は stream.py の頭にある。

EP_map の決まり: 項目は、AUD の primary_pic_type が 0（I スライスだけ）で SPS を持つピクチャー、つまり GOP の先頭と
1 対 1 に対応する。番地は、そのピクチャーの PES が始まるパケット。PTS は 512 の倍数に切り捨てた値。プレーヤーは、
求める時刻を超えない最後の項目の番地から読み始める（libbluray の clpi_lookup_spn）。そこに SPS と I ピクチャーが
無ければ復号を始められず、GOP の先頭が項目に無ければ、その分だけ手前から読むことになる。

PTS / DTS / PCR は 33 ビットで、約 26.5 時間で一周する。一周は後戻りとして不合格にする。静止画のような映像を 26 時間
より長く入れたディスクは、この検査を通らない。
"""

import collections
import itertools

from bdmv import CODING_AC3, CODING_H264, PCR_PID, StreamAttr
from stream import AC3_FRAME_TICKS, AUDIO_PID, MAX_BITRATE, MAX_CPB, STEREO_48K, VIDEO_PID, Ac3

# PCR の間隔は H.222.0 2.7.2 で 0.1 秒以下。tsMuxeR はフレームの切れ目でだけ PCR を書くので、29.97 では 3 フレーム
# （100.1 ミリ秒）になり、0.1% だけ超える。間隔を縮める設定は無い。ここまでは認め、これより長いものは認めない
MAX_PCR_GAP = 3 * 3003 * 300
# PCR の誤差の許容（H.222.0 2.4.2.2）。±500 ナノ秒
PCR_TOLERANCE = 13
# 最後の 1 回の間隔と、最後の PCR から終わりまでの上限。tsMuxeR は、前の PCR から 7000 目盛り（90kHz）以上たった
# 最初のフレームの頭で PCR を書く。終わり際は映像がもう無く、2880 目盛りごとの AC-3 のフレームだけが残るので、
# 7000 + 2880 = 9880 目盛り（109.8 ミリ秒）まで延びうる。後ろに絵がほとんど無いこの 1 回に限って認める。
# 最後の PCR から終わりまでは H.222.0 に決まりが無いが、時計の無いまま続くデータを通さないよう、同じ値で抑える
MAX_LAST_PCR_GAP = (7000 + 2880) * 300
# PAT か PMT の無い時間の上限（150 ミリ秒）。H.222.0 に間隔の決まりは無い。tsMuxeR は PCR を書くときに、その
# 数パケット手前に 2 つの表を書くので、間隔も PCR と同じ 109.8 ミリ秒までに、パケットの間の数ミリ秒を足した長さに
# 収まる（実測の最長は 108.5、最後の表から終わりまでが 106.5）。1 回抜けると、短くても 2 フレーム × 2 の 166 ミリ秒に
# なるので、間の値にすれば、正しいものを落とさずに 1 回の抜けも見つかる
MAX_PSI_GAP = 150 * 27_000
# 復号より早く届きすぎると受信側のバッファがあふれる。音声は 1 秒まで（H.222.0 2.4.2.6）。映像も 1 秒にする
# （48Mbps で 1 秒なら 48Mbit で、レベル 4.1 の CPB の上限 75Mbit に収まる）
MAX_EARLY = 27_000_000
MIN_SLICES = 4
MAX_REF_FRAMES = 4  # レベル 4.1 の DPB 32768 マクロブロック ÷ 1 フレーム 8160
EP_PTS_UNIT = 512
MARK_LATE = 90

Form = collections.namedtuple("Form", "name progressive fps format rate gop frame")
# BD で許す映像の形式と、make の決めた GOP の長さの上限。fps は 1001 秒あたりのフレーム数、frame は 1 フレームの
# 90kHz の目盛りの 4 倍（23.976p では 3753.75 目盛りで、割り切れない）。format と rate は clpi / mpls での番号
FORMS = (
    Form("23.976p", True, 24000, format=6, rate=1, gop=24, frame=15015),
    Form("59.94i", False, 30000, format=4, rate=4, gop=30, frame=12012),
)


def find_form(sps):
    """SPS のフレームレートと走査方式に当たる BD の形式。無ければ None。"""
    for form in FORMS:
        # SPS の 1 目盛りは 1 フィールド分なので、1 秒のフレーム数は scale / (2 * ticks)
        if form.progressive == sps.progressive and sps.scale * 1001 == form.fps * 2 * sps.ticks:
            return form
    return None


def check_video(scan, form, report):
    sps, aus = scan.sps, scan.aus
    fps = sps.scale / (2 * sps.ticks)
    way = "プログレッシブ" if sps.progressive else "インターレース"
    report(form is not None and sps.fixed, f"映像: 23.976p か 59.94i の固定フレームレート（実際は {fps:.3f} フレーム/秒の{way}）")
    report((sps.width, sps.height) == (1920, 1080), f"映像: 大きさが 1920x1080（実際は {sps.width}x{sps.height}）")
    report(
        sps.level in (40, 41) and sps.refs <= MAX_REF_FRAMES and (sps.dpb or 0) <= MAX_REF_FRAMES,
        f"映像: レベルが 4.1 以下で、参照フレームが {MAX_REF_FRAMES} 枚以下"
        f"（実際はレベル {sps.level / 10}、参照 {sps.refs} 枚、バッファ {sps.dpb} 枚）",
    )
    report(
        sps.depth == (8, 8) and sps.aspect == 1 and not sps.full_range and sps.color == (1, 1, 1),
        "映像: 8 ビット、正方形の画素、BT.709 の限定レンジ"
        f"（実際はビット数 {sps.depth}、画素の比 {sps.aspect}、全域 {sps.full_range}、色 {sps.color}）",
    )
    rate, buffer = sps.hrd
    report(
        rate <= MAX_BITRATE and buffer <= MAX_CPB,
        f"映像: HRD の最大レートが 30Mbps 以下、バッファが 30Mbit 以下（実際は {rate} と {buffer}）",
    )
    trouble = find_buffer_trouble(sps, aus)
    report(trouble is None, "映像: 宣言したレートとバッファで、どの絵も復号に間に合う" + (f"（{trouble}）" if trouble else ""))
    fewest = min(au.slices for au in aus)
    report(fewest >= MIN_SLICES, f"映像: 1 ピクチャーが {MIN_SLICES} スライス以上（最少は {fewest}）")

    heads = [n for n, au in enumerate(aus) if au.head]
    # SPS・I スライスだけの絵・バッファの SEI と、IDR でなければ復号を始められる印の SEI が揃うこと
    ready = [au.head and au.intra and au.initial_delay is not None and (au.idr or au.recovery) for au in aus]
    bad = next((n for n, au in enumerate(aus) if not ready[n] and (n == 0 or au.head or au.idr)), None)
    report(
        aus[0].idr and bad is None,
        "映像: 最初が IDR で、どの GOP の先頭からも復号を始められる"
        + ("" if bad is None else f"（{bad + 1} 枚目からは始められない）"),
    )
    if form:
        longest = max(b - a for a, b in zip(heads, [*heads[1:], len(aus)]))
        report(longest <= form.gop, f"映像: GOP が {form.gop} フレーム以内（最長は {longest}）")
        orders = {au.pic_struct for au in aus}
        # 0 はフレーム、3 は上のフィールドが先（インターレースだけ）。どちらも繰り返しが無い
        usual = orders in (({0}, {None}) if form.progressive else ({0}, {3}))
        report(usual, f"映像: フィールドの順が一定で、繰り返しが無い（pic_struct は {sorted(map(str, orders))}）")


def find_buffer_trouble(sps, aus):
    """復号器のバッファ（CPB）の動きを、宣言どおりの最大レートと大きさで確かめ、だめなら理由を返す（H.264 付録 C）。

    絵は復号の時刻に丸ごと取り出され、空いた分は最大レートで満ちる。GOP の先頭からは、そこに書かれた時間だけためて
    再生を始められるので、たまっている量はそこで書かれた値まで減らして数え直す。端数が出ないよう、量は SPS の
    time_scale 倍のビット数で持つ。
    """
    rate, size = sps.hrd
    full = level = size * sps.scale
    for n, au in enumerate(aus, 1):
        if au.initial_delay is not None:
            if not au.initial_delay:
                return f"{n} 枚目の、始める前にためる時間が 0"
            # 書かれた値は 90kHz に切り上げてある（C.3 の 1）
            if au.initial_delay > -(-level * 90_000 // (rate * sps.scale)):
                return f"{n} 枚目に、実際より多くたまっていると書かれている"
            level = min(level, au.initial_delay * rate * sps.scale // 90_000)
        level -= au.size * 8 * sps.scale
        if level < 0:
            return f"{n} 枚目が復号に間に合わない"
        level = min(full, level + rate * 2 * sps.ticks)
    return None


def check_streams(scan, form, playlist, clip, report):
    """mpls・clpi・PMT に書かれた形式が、実際のストリームと同じであること。"""
    report(scan.pmt.pcr_pid == PCR_PID, f"PMT の PCR の PID が 0x{PCR_PID:04X}（実際は 0x{scan.pmt.pcr_pid:04X}）")
    report(
        scan.ac3 == Ac3(48000, 2, 448_000),
        f"音声: AC-3、48kHz、2 チャンネル、448kbps（実際は {scan.ac3.channels} チャンネル、{scan.ac3.bitrate // 1000}kbps）",
    )
    if not form:
        return
    real = [StreamAttr(VIDEO_PID, CODING_H264, form.format, form.rate), StreamAttr(AUDIO_PID, CODING_AC3, *STEREO_48K)]
    for name, written in (("mpls", playlist.items[0].streams), ("clpi", clip.streams), ("PMT", scan.pmt.streams)):
        report(written == real, f"{name} に書かれたストリームの形式が実際と同じ")


def ep_entry(au):
    """このピクチャーが EP_map に載るときの項目。"""
    return au.pts // EP_PTS_UNIT * EP_PTS_UNIT, au.packet


def check_random_access(scan, playlist, clip, report):
    real = [ep_entry(au) for au in scan.aus if au.head]
    wrong = next((n for n, (a, b) in enumerate(itertools.zip_longest(clip.ep_map, real), 1) if a != b), None)
    report(
        wrong is None,
        "EP_map が GOP の先頭と 1 対 1 に合う" + (f"（{wrong} 番目が違う。項目 {len(clip.ep_map)}、GOP {len(real)}）" if wrong else ""),
    )
    entries = set(clip.ep_map)
    # チャプターは IDR より前に来てはいけない（前の動画の終わりから再生が始まりうる）。遅れは 1 ミリ秒まで
    idrs = [(au.pts, ep_entry(au) in entries) for au in scan.aus if au.idr]
    for n, mark in enumerate(playlist.marks, 1):
        found = [listed for pts, listed in idrs if 0 <= mark.time * 2 - pts <= MARK_LATE]
        report(bool(found), f"チャプター {n} が IDR の先頭にある")
        report(not found or found[0], f"チャプター {n} の IDR が EP_map にある")


def check_times(scan, form, clip, report):
    """表示の時刻が等間隔で、クリップの始まりと終わりが映像と、音声の範囲も映像と合うこと。"""
    report(scan.pts_ok, "映像の DTS と音声の PTS が後戻りしない")
    ordered = sorted(scan.aus, key=lambda au: au.order)
    wrong = next((n for n, (a, b) in enumerate(zip(ordered, ordered[1:]), 2) if a.order == b.order or a.pts >= b.pts), None)
    report(
        wrong is None,
        "映像: 表示の順（PTS）が、映像に書かれた絵の順と同じ" + (f"（表示する順で {wrong} 番目が違う）" if wrong else ""),
    )
    if not form:
        return
    aus = scan.aus
    shown = sorted(au.pts for au in aus)
    first, frame = shown[0], form.frame
    # 目盛りに丸めた分だけずれる。DTS は起点も丸めてあるので、その分も認める
    even = all(abs((pts - first) * 4 - n * frame) <= 4 for n, pts in enumerate(shown))
    even = even and all(abs((au.dts - aus[0].dts) * 4 - n * frame) <= 8 for n, au in enumerate(aus))
    report(even and all(au.pts >= au.dts for au in aus), "映像: PTS と DTS がフレームレートどおりの等間隔で、欠けも重なりも無い")

    end = first + len(aus) * frame / 4
    report(clip.start * 2 == first, f"クリップの開始 {clip.start * 2} が最初の絵の表示 {first} と同じ")
    # clpi は 45kHz（2 目盛り）に切り捨てた値
    report(0 <= end - clip.end * 2 < 2, f"クリップの終了 {clip.end * 2} が最後の絵の終わり {end:.0f} と同じ")
    report(
        first - AC3_FRAME_TICKS < scan.audio_start <= first,
        f"音声の始まり {scan.audio_start} が映像の始まり {first} と、AC-3 の 1 フレームより違わず、遅れない",
    )
    # 音声の長さは 48kHz のサンプルに丸めてあり、半サンプル（1 目盛り弱）短いことがある
    report(
        -1 <= scan.audio_end - end <= AC3_FRAME_TICKS,
        f"音声の終わり {scan.audio_end} が映像の終わり {end:.0f} より早くなく、AC-3 の 1 フレームより長く続かない",
    )
    report(scan.audio_steps_ok, "音声: フレームが隙間なく続く")


def check_multiplex(scan, clip, report):
    limit = clip.rate * 8
    report(
        scan.max_rate <= limit,
        f"転送レートが {limit / 1e6:g}Mbps 以下（最大は {scan.max_rate / 1e6:.1f}Mbps）",
        by_rate=True,
    )
    report(scan.pcr_ok, "PCR が後戻りしない")
    report(
        scan.pcr_drift <= PCR_TOLERANCE,
        f"PCR と到着時刻の進みが同じ（ずれは最大 {scan.pcr_drift / 27:.1f} マイクロ秒）",
    )
    report(
        scan.pcr_gap <= MAX_PCR_GAP and max(scan.pcr_last_gap, scan.pcr_tail) <= MAX_LAST_PCR_GAP,
        f"PCR の間隔が {MAX_PCR_GAP / 27_000:.1f} ミリ秒以下で（最後だけ {MAX_LAST_PCR_GAP / 27_000:.1f}）、終わりまで続く"
        f"（最長 {scan.pcr_gap / 27_000:.1f}、最後 {scan.pcr_last_gap / 27_000:.1f}、その後ろ {scan.pcr_tail / 27_000:.1f}）",
    )
    report(
        scan.psi_gap <= MAX_PSI_GAP,
        f"PAT と PMT が {MAX_PSI_GAP / 27_000:.0f} ミリ秒以内の間隔で、終わりまで続く（最長 {scan.psi_gap / 27_000:.1f}）",
    )
    margin = min(au.dts * 300 - au.last_arrival for au in scan.aus)
    early = max(au.dts * 300 - au.first_arrival for au in scan.aus)
    for name, late, soon in (("映像", margin, early), ("音声", scan.audio_margin, scan.audio_early)):
        report(late >= 0, f"{name}: どのパケットも復号に間に合う（余裕は最小 {late / 27_000:.0f} ミリ秒）")
        report(soon <= MAX_EARLY, f"{name}: 復号の 1 秒より前に届かない（最大 {soon / 27_000:.0f} ミリ秒前）")


def check_originals(scan, report):
    """m2ts に入れる前のファイルを渡されたとき、取り出した中身がそれと同じであること。"""
    for pid, name in ((VIDEO_PID, "映像"), (AUDIO_PID, "音声")):
        if pid in scan.differs:
            at = scan.differs[pid]
            report(at is None, f"{name}が元のファイルとバイト単位で同じ" + ("" if at is None else f"（{at} バイト目から違う）"))


def check(scan, playlist, clip, report):
    """検査 5（クリップ情報）・6（映像と音声）・7（多重化）。

    report(合否, 文言) のほか、転送レートの項目だけは by_rate=True を付けて呼ぶ。
    """
    report(scan.packets == clip.packets, f"clpi のパケットの数 {clip.packets} が m2ts の {scan.packets} と同じ")
    form = find_form(scan.sps)
    check_video(scan, form, report)
    check_streams(scan, form, playlist, clip, report)
    check_random_access(scan, playlist, clip, report)
    check_times(scan, form, clip, report)
    check_multiplex(scan, clip, report)
    check_originals(scan, report)
