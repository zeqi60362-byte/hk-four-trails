# -*- coding: utf-8 -*-
"""Build data/points.js from the point-indicator workbook.

除了把 xlsx 压缩成 JS，这一步还负责把点位放回**沿径的正确顺序**：

xlsx 里的 dist_km 是采集顺序上的累计里程（全景沿路线开车/步行拍下来的先后），
不是"从起点算起的沿径里程"。麦理浩径就是从第 6 段（大埔道）开始拍的，
所以起点（北潭涌）会落在剖面图的中间。这里用 data/track.js 里的官方 40 m
轨迹把每个点投影到轨迹上，得到沿径里程 km，再按 km 排序、重写 dist_km，
于是剖面图从左到右就是第 1 段 → 最后一段。

用法：
    python tools/build_data.py [点位表.xlsx]
"""
import json
import os
import sys

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
TRACK_JS = os.path.join(ROOT, 'data', 'track.js')
ORDER = ['M', 'W', 'H', 'L']
R_KM = 6371.0088          # 地球半径，km
GAP_KM = 0.15             # 相邻两点超过 150 m 视为轨迹断开（用于地图连线）
CHUNK = 600               # 投影分块，控制内存


def find_source():
    if len(sys.argv) > 1:
        return sys.argv[1]
    xs = [f for f in os.listdir(ROOT) if f.lower().endswith('.xlsx') and '备份' not in f and '_v1_v1' not in f]
    xs.sort()
    if not xs:
        sys.exit('找不到点位表 xlsx，请把它放在项目根目录，或把它作为第一个参数传入。')
    return os.path.join(ROOT, xs[0])


def load_track():
    """读取 window.TRAIL_TRACK={"M":[[[km,lat,lon,elev],...]],...}"""
    if not os.path.exists(TRACK_JS):
        return None
    s = open(TRACK_JS, encoding='utf-8').read()
    return json.loads(s[s.index('=') + 1:s.rindex(';')])


def project(df, track):
    """把每个点投影到本径的官方轨迹上。

    返回 (沿径里程 km, 偏离轨迹的米数, 轨迹分段号)。
    轨迹分段号用来区分跨海/断开的几截（例如卫奕信径在维多利亚港分两截），
    同一里程上按分段号排序即可保证行进方向正确。
    """
    lat0 = float(np.nanmean(df.lat.values))
    kx = np.radians(1.0) * R_KM * np.cos(np.radians(lat0))   # 每度经度 = kx km
    ky = np.radians(1.0) * R_KM                              # 每度纬度 = ky km

    along = np.full(len(df), np.nan)
    off = np.full(len(df), np.nan)
    part = np.zeros(len(df), dtype=int)

    for code, parts in track.items():
        m = (df.trail_code == code).values
        if not m.any():
            continue
        px = df.lon.values[m] * kx
        py = df.lat.values[m] * ky
        n = m.sum()
        best = np.full(n, np.inf)
        bkm = np.zeros(n)
        bpart = np.zeros(n, dtype=int)

        verts = []
        for pi, p in enumerate(parts):
            a = np.asarray(p, dtype=float)
            verts.append((pi, a[:, 0], a[:, 2] * kx, a[:, 1] * ky))
        vkm = np.concatenate([v[1] for v in verts])
        vx = np.concatenate([v[2] for v in verts])
        vy = np.concatenate([v[3] for v in verts])
        vpart = np.concatenate([np.full(len(v[1]), v[0], dtype=int) for v in verts])

        for a0 in range(0, n, CHUNK):
            a1 = min(n, a0 + CHUNK)
            d2 = (vx[None, :] - px[a0:a1, None]) ** 2 + (vy[None, :] - py[a0:a1, None]) ** 2
            j = np.argmin(d2, axis=1)
            dm = d2[np.arange(a1 - a0), j]
            best[a0:a1] = dm
            bkm[a0:a1] = vkm[j]
            bpart[a0:a1] = vpart[j]

        along[m] = bkm
        off[m] = np.sqrt(best) * 1000.0
        part[m] = bpart

    return along, off, part


def main():
    src = find_source()
    print('source:', os.path.basename(src))
    df = pd.read_excel(src, '点位指标')

    df['t'] = df.trail_code.map({c: i for i, c in enumerate(ORDER)})
    df['seq_km'] = df.dist_km            # 采集顺序里程（原列），用来报告这次调整了多少
    df = df.sort_values(['t', 'fid']).reset_index(drop=True)

    track = load_track()
    if track:
        along, off, part = project(df, track)
        if np.isnan(along).any():
            sys.exit('投影失败：有点位没有落到任何轨迹上。')
        df['km'] = along
        df['part'] = part
        # 先里程、再轨迹分段（同一里程处，前一截在前）、最后 fid
        df = df.sort_values(['t', 'km', 'part', 'fid'], kind='stable').reset_index(drop=True)
        df['dist_km'] = df.km
        print('projected on track: off-trail median %.1f m, max %.1f m' % (np.median(off), off.max()))
        for code, g in df.groupby('trail_code'):
            shift = np.abs(g.dist_km.values - g.seq_km.values)
            print('   %s  km %.2f -> %.2f  n=%4d  max step %5.0f m  km shifted by %.1f (median) / %.1f (max)'
                  % (code, g.dist_km.min(), g.dist_km.max(), len(g),
                     np.max(np.diff(g.dist_km.values)) * 1000, np.median(shift), shift.max()))
    else:
        print('warning: data/track.js 不存在，保留 xlsx 原始里程与顺序')
        df['dist_km'] = df.dist_km

    # 断点标记：地图上把同一段里断开的两端连起来，跨不过去的地方留空
    gap = np.zeros(len(df), int)
    for t, g in df.groupby('t'):
        idx = g.index.values
        la, lo = np.radians(g.lat.values), np.radians(g.lon.values)
        d = R_KM * np.sqrt(np.diff(la) ** 2 + (np.cos(la[1:]) * np.diff(lo)) ** 2)
        gap[idx[1:][d > GAP_KM]] = 1
    df['gap'] = gap

    df['q'] = (df.quality_flag == '低').astype(int)
    df['ym'] = df.pano_date.str[:4].astype(int) * 100 + df.pano_date.str[5:7].astype(int)

    cols = {'fid': 0, 't': 0, 'gap': 0, 'q': 0, 'ym': 0, 'dist_km': 3, 'lat': 6, 'lon': 6,
            'offset_m': 1, 'dem_m': 1, 'qc_lap_bottom': 0, 'qc_lum': 0,
            'tree_N': 1, 'tree_E': 1, 'tree_S': 1, 'tree_W': 1, 'tree_frac': 3,
            'gvi': 3, 'sky_frac': 3,
            'h_tree_max': 1, 'h_built_max': 1, 'h_terrain_max': 1, 'h_obs_max': 1,
            'e_08': 3, 'e_10': 3, 'e_12': 3, 'e_14': 3, 'static_share': 3,
            'e_arr_08': 3, 'e_arr_10': 3, 'e_arr_12': 3, 'e_arr_14': 3}
    out = {}
    for c, r in cols.items():
        v = df[c].round(r)
        out[c] = [None if pd.isna(x) else (int(x) if r == 0 else float(x)) for x in v]

    trails = [{'code': 'M', 'en': 'MacLehose Trail', 'cn': '麦理浩径', 'color': '#0072B2'},
              {'code': 'W', 'en': 'Wilson Trail', 'cn': '卫奕信径', 'color': '#E69F00'},
              {'code': 'H', 'en': 'Hong Kong Trail', 'cn': '港岛径', 'color': '#CC79A7'},
              {'code': 'L', 'en': 'Lantau Trail', 'cn': '凤凰径', 'color': '#009E73'}]

    data = {'n': len(df), 'trails': trails, 'cols': out, 'source': os.path.basename(src)}
    s = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    with open(os.path.join(ROOT, 'data', 'points.js'), 'w', encoding='utf-8') as fh:
        fh.write('window.TRAIL_DATA=' + s + ';\n')

    if track:
        print('every sample keeps its panorama, only its position on the axis changed.')
    print('%.2f MB written, %d gap flags' % (len(s) / 1e6, int(df.gap.sum())))


if __name__ == '__main__':
    main()
