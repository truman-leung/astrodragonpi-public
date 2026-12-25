"""Decisive check of the FITS pixel decode: Astropy reference vs my reader.

Correct rule (FITS BZERO=32768, BITPIX=16): physical = uint16_bits XOR 0x8000,
i.e. the stored unsigned 16-bit word with its sign bit flipped (astropy returns
exactly this as uint16).  The naive `uint16_bits - 32768` is only equal to it
where bit 15 is set (physical < 32768) and is wrong by 65536 above that.
Verifies the reader used by phases A/B/D and reports saturated pixels.
"""
import sys, os, glob
sys.dont_write_bytecode = True
import numpy as np
from astropy.io import fits

CWD = os.getcwd()
LONGDIR = os.path.join(CWD, 'tracking-on-long', '23h52m32s')
N1, N2, HDR = 3856, 2180, 5760


def ref(path):
    with fits.open(path, memmap=False) as h:
        assert h[0].data.dtype == np.uint16, h[0].data.dtype
        return h[0].data.astype(np.float32)


def mine(path):
    u = np.fromfile(path, dtype='>u2', count=N1 * N2, offset=HDR)
    return np.bitwise_xor(u, np.uint16(0x8000)).astype(np.float32).reshape(N2, N1)


def naive(path):
    u = np.fromfile(path, dtype='>u2', count=N1 * N2, offset=HDR)
    return (u.astype(np.float32) - 32768.0).reshape(N2, N1)


toks = [len(glob.glob(os.path.join(LONGDIR, '*.fits'))) and 0]
for tok in [3041, 3091, 3094, 3185, 4517, 4534, 7092]:
    p = glob.glob(os.path.join(LONGDIR, 'tracking-on-long__%06d__*.fits' % tok))[0]
    r, m, nv = ref(p), mine(p), naive(p)
    print('tok %5d: astropy  min=%7.0f median=%7.0f max=%7.0f  clipped(>=65520)=%d'
          % (tok, r.min(), np.median(r), r.max(), int((r >= 65520).sum())))
    print('           mine == astropy : %s ;  naive-32768 differs in %d px (min %s max %s)'
          % (np.array_equal(m, r), int((nv != r).sum()),
             ('%.0f' % nv.min()) if (nv != r).any() else '-',
             ('%.0f' % nv.max()) if (nv != r).any() else '-'))
