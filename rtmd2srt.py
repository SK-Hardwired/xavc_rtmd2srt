# -*- coding: utf-8 -*-
import os

#multi-platform keyboard intercept load
if os.name == 'nt':
    import msvcrt
else:
    import select
import sys
import re
import io
import struct
import mmap
import math
import subprocess

# ---------------------------------------------------------------------------
# Minimal bit stream helpers
# Replaces the old bitstring dependency (bitstring 4/5 changed API), keeping the
# find()/pos/read() style used by the RTMD tag getters below.
# ---------------------------------------------------------------------------
import shutil


class ReadError(Exception):
    pass


def _hex_to_bits(s):
    h = s[2:] if s.startswith('0x') else s
    if len(h) % 2:
        h = h + '0'
    return ''.join('{:08b}'.format(b) for b in bytes.fromhex(h))


def _pattern_bits(pattern):
    if isinstance(pattern, str):
        return _hex_to_bits(pattern)
    if isinstance(pattern, (bytes, bytearray)):
        return ''.join('{:08b}'.format(b) for b in pattern)
    raise TypeError('unsupported pattern: %r' % (pattern,))


def _parse_spec(spec):
    """Return (kind, nbits) for read() spec: int or 'uint:16' / 'int:4' / 'intbe:16'."""
    if isinstance(spec, int):
        return 'uint', spec
    kind, n = spec.split(':')
    return kind, int(n)


class BitValue(object):
    """Value returned by read(): .uint .int .hex .tobytes() and '0x..' comparison."""

    def __init__(self, bits):
        self._bits = bits

    @property
    def uint(self):
        return int(self._bits, 2) if self._bits else 0

    @property
    def int(self):
        v = self.uint
        n = len(self._bits)
        if n and (v & (1 << (n - 1))):
            v -= 1 << n
        return v

    @property
    def hex(self):
        bits = self._bits
        if len(bits) % 8:
            bits = bits + '0' * (8 - len(bits) % 8)
        return '{:0{}x}'.format(int(bits, 2), len(bits) // 4) if bits else ''

    def tobytes(self):
        bits = self._bits
        if len(bits) % 8:
            bits = bits + '0' * (8 - len(bits) % 8)
        return bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))

    def __eq__(self, other):
        if isinstance(other, str) and other.startswith('0x'):
            return self.uint == int(other, 16)
        if isinstance(other, BitValue):
            return self._bits == other._bits
        return NotImplemented

    def __ne__(self, other):
        r = self.__eq__(other)
        return NotImplemented if r is NotImplemented else not r

    def __len__(self):
        return len(self._bits)

    def __repr__(self):
        return 'BitValue(0x{})'.format(self.hex)


def BitArray(value):
    """Stand-in for bitstring.BitArray(...) usage in this script."""
    if isinstance(value, BitValue):
        return value
    if isinstance(value, (bytes, bytearray)):
        return BitValue(''.join('{:08b}'.format(b) for b in value))
    raise TypeError('unsupported BitArray argument: %r' % (value,))


class BitChunk(object):
    """Bit-addressed view over an in-memory bytes block (one RTMD block)."""

    def __init__(self, data, pos=0, nbits=None):
        self.data = data
        self.pos = pos
        self.nbits = len(data) * 8 if nbits is None else nbits
        self._bits = None

    def bits(self):
        if self._bits is None:
            self._bits = ''.join('{:08b}'.format(b) for b in self.data)
        return self._bits

    def find(self, pattern, start=None, bytealigned=True):
        sb = self.bits()
        pat = _pattern_bits(pattern)
        p = sb.find(pat, 0 if start is None else start)
        while p >= 0 and bytealigned and (p % 8) != 0:
            p = sb.find(pat, p + 1)
        if p < 0:
            return ()
        self.pos = p
        return (p,)

    def rfind(self, pattern, bytealigned=True):
        sb = self.bits()
        pat = _pattern_bits(pattern)
        p = sb.rfind(pat)
        while p >= 0 and bytealigned and (p % 8) != 0:
            p = sb.rfind(pat, 0, p)
        if p < 0:
            return ()
        self.pos = p
        return (p,)

    def read(self, spec):
        kind, n = _parse_spec(spec)
        if self.pos + n > self.nbits:
            raise ReadError('not enough data in RTMD block (pos=%d, need=%d, len=%d)'
                            % (self.pos, n, self.nbits))
        v = BitValue(self.bits()[self.pos:self.pos + n])
        self.pos += n
        if isinstance(spec, str):
            # bitstring returns plain ints for formatted reads like 'int:4' / 'uint:12'
            return v.int if kind.startswith('int') else v.uint
        return v

    def __contains__(self, pattern):
        return self.bits().find(_pattern_bits(pattern)) >= 0

    def __eq__(self, other):
        if isinstance(other, str) and other.startswith('0x'):
            return self.bits()[:self.nbits] == _hex_to_bits(other)
        return NotImplemented

    def __ne__(self, other):
        r = self.__eq__(other)
        return NotImplemented if r is NotImplemented else not r

    @property
    def hex(self):
        return BitValue(self.bits()[:self.nbits]).hex

    def tofile(self, f):
        f.write(BitValue(self.bits()[:self.nbits]).tobytes())


class ConstBitStream(object):
    """Read-only bit stream over a file (mmap based; byte-aligned find/reads)."""

    def __init__(self, filename=None, offset=0, data=None):
        self._f = open(filename, 'rb')
        self._mm = mmap.mmap(self._f.fileno(), 0, access=mmap.ACCESS_READ)
        self._base = offset // 8
        self._size_bits = (len(self._mm) - self._base) * 8
        self.pos = 0

    def close(self):
        self._mm.close()
        self._f.close()

    def find(self, pattern, start=None, bytealigned=True):
        bits = _pattern_bits(pattern)
        if len(bits) % 8:
            raise ValueError('only byte-aligned patterns are supported')
        pb = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
        start_bit = self.pos if start is None else start
        start_byte = start_bit // 8
        idx = self._mm.find(pb, self._base + start_byte)
        if idx < 0:
            return ()
        p = (idx - self._base) * 8
        self.pos = p
        return (p,)

    def rfind(self, pattern, bytealigned=True):
        bits = _pattern_bits(pattern)
        if len(bits) % 8:
            raise ValueError('only byte-aligned patterns are supported')
        pb = bytes(int(bits[i:i + 8], 2) for i in range(0, len(bits), 8))
        idx = self._mm.rfind(pb, self._base)
        if idx < 0:
            return ()
        p = (idx - self._base) * 8
        self.pos = p
        return (p,)

    def read(self, spec):
        kind, n = _parse_spec(spec)
        if self.pos + n > self._size_bits:
            raise ReadError('read past end of file')
        start = self.pos
        end = start + n
        first = start // 8
        last = (end + 7) // 8
        raw = self._mm[self._base + first:self._base + last]
        bits = ''.join('{:08b}'.format(b) for b in raw)
        off = start % 8
        self.pos = end
        v = BitValue(bits[off:off + n])
        if isinstance(spec, str):
            return v.int if kind.startswith('int') else v.uint
        return v

    def __getitem__(self, sl):
        start = 0 if sl.start is None else sl.start
        stop = self._size_bits if sl.stop is None else sl.stop
        if start % 8 == 0 and (stop - start) % 8 == 0:
            data = self._mm[self._base + start // 8:self._base + stop // 8]
            return BitChunk(bytes(data))
        first = start // 8
        last = (stop + 7) // 8
        raw = self._mm[self._base + first:self._base + last]
        bits = ''.join('{:08b}'.format(b) for b in raw)
        off = start % 8
        return BitValue(bits[off:off + (stop - start)])


# TrackPointExtension namespace (Garmin v1, understood by DashWare and other tools)
GPXTPX_NS = 'http://www.garmin.com/xmlschemas/TrackPointExtension/v1'
from datetime import datetime, timedelta, timezone
import argparse
import gpxpy
import gpxpy.gpx
#import gpxpy.gpx as mod_gpx

try:
    import lxml.etree as mod_etree  # Load LXML or fallback to cET or ET
except:
    try:
        import xml.etree.cElementTree as mod_etree
    except:
        import xml.etree.ElementTree as mod_etree

#Variables



parser = argparse.ArgumentParser(description='Extracts realtime meta-data from XAVC files and put to SRT (subtitle) file',)

parser.add_argument('infile',help='Put SOURCE XAVC S file path (ends with .MP4')
parser.add_argument('-muxmkv', action='store_true', help='Key to mux meta-data srt stream into new MKV file with ffmpeg')
parser.add_argument('-sidecar', action='store_true', help='Key to generate XML sidecar file from XAVC S file (if you lost original XML sidecar written by camera)')
parser.add_argument('-gpx', action='store_true', help='Write GPX Track file if GPS data available')
parser.add_argument('-check',action='store_true', help='Just output some basic file data')
parser.add_argument('-sens',action='store_true', help='Try to extract embedded gyroscope, accelerometer and OSS-sensor data if found (RX0M2 and RX100M7 only yet)')
parser.add_argument('-timeonly',action='store_true', help='Write only the recording time (camera timestamp tag 0xe304) to the SRT file')

args = parser.parse_args()

#print (args)

'''
GENERAL RTMD tags FORMAT

TAG ID (2 bytes)
ver? (1 byte)
tag length (1 byte)
TAG value (length = tag length)

RDD 18 tags from Mediainfo MXF parser (https://github.com/MediaArea/MediaInfoLib/blob/master/Source/MediaInfo/Multiple/File_Mxf.cpp):
0x3210: return "CaptureGammaEquation";
    060E2B34040101010401010101020000 = rec.709
    060E2B34040101010401010101030000 = SMPTE ST 240
    06.0E.2B.34.04.01.01.vv.0E.xx.xx.xx.xx.xx.xx.xx = custom

0x3219 = CaptureColorPrimaries (rec709, S-Logx, Rec2100-HLG, e.t.c.)
0x321A = Coding Equations = (rec.709, rec2020nc, e.t.c.)

0x8000: return "IrisFNumber";
0x8001: return "FocusPositionFromImagePlane";
0x8002: return "FocusPositionFromFrontLensVertex";
0x8003: return "MacroSetting";
0x8004: return "LensZoom35mmStillCameraEquivalent";
0x8005: return "LensZoomActualFocalLength";
0x8006: return "OpticalExtenderMagnification";
0x8007: return "LensAttributes";
0x8008: return "IrisTNumber";
0x8009: return "IrisRingPosition";
0x800A: return "FocusRingPosition";
0x800B: return "ZoomRingPosition";
0x8100: return "AutoExposureMode";
0x8101: return "AutoFocusSensingAreaSetting";
0x8102: return "ColorCorrectionFilterWheelSetting";
0x8103: return "NeutralDensityFilterWheelSetting";
0x8104: return "ImageSensorDimensionEffectiveWidth";
0x8105: return "ImageSensorDimensionEffectiveHeight";
0x8106: return "CaptureFrameRate";
0x8107: return "ImageSensorReadoutMode";
0x8108: return "ShutterSpeed_Angle";
0x8109: return "ShutterSpeed_Time";
0x810A: return "CameraMasterGainAdjustment";
0x810B: return "ISOSensitivity";
0x810C: return "ElectricalExtenderMagnification";
0x810D: return "AutoWhiteBalanceMode";
0x810E: return "WhiteBalance";
0x810F: return "CameraMasterBlackLevel";
0x8110: return "CameraKneePoint";
0x8111: return "CameraKneeSlope";
0x8112: return "CameraLuminanceDynamicRange";
0x8113: return "CameraSettingFileURI";
0x8114: return "CameraAttributes";
0x8115: return "ExposureIndexofPhotoMeter";
0x8116: return "GammaForCDL";
0x8117: return "ASC_CDL_V12";
0x8118: return "ColorMatrix";
0xE000: UDAM ID (10 bytes) ???

unkn tags
E300 - 1 byte - in XAVC S always = 00
E301 - 4 bytes - ISO?
E302 - 1 byte - in XAVC S always = 01
E303 - 1 byte - in XAVC S always = FF (255)
E304 - 8 bytes - Current record date and time in YY-YY-MM-DD-HH-MM-SS format



'''

def getfn():
    k=sub.find('0x8000',bytealigned = True)
    if len(k) == 0 :
        fn = 'N/A'
        return fn
    sub.pos+=32
    fn = sub.read(16).uint
    fn= 2**((1-float(fn)/65536)*8)
    fn=round(fn,1)
    return str(fn)


def getdist():
#DIST TAG = 0x8001
    k=sub.find('0x8001',bytealigned = True)
    if len(k) == 0 :
        dist = 'N/A'
        return dist
    try:
        sub.pos+=32
        diste = sub.read('int:4')
        distm = sub.read('uint:12')
        dist = float(distm*(10**diste))
        dist = round(dist,4)
        if dist >= 65500 :
            dist = 'Inf.'
        else: dist = str(dist)+'m'
    except (ReadError, ValueError) : return 'N/A'
    return dist

#Get Accel/Gyro TEST

gyro_temp = ['frame,ts,pitch,roll,yaw']
acc_temp = ['frame,ts,x,y,z']
oss_temp = ['frame,ts,scan,x,y,unkn']

gyro_ts = 0
acc_ts = 0
oss_ts = 0

#0xe43b
def get_gyro():
    global gyro_ts
    k=sub.find('0xe43b',bytealigned = True)
    if len(k) == 0 :
        return None
    try:
        sub.pos+=32
        rows = sub.read('int:32')
        sets = sub.read('int:32')
        if rows <= 0:
            return None
        #os.system('cls')
        #sys.stdout.write ('\rFrame: '+str(c))
        for i in range(rows):
            pitch = sub.read('intbe:16')
            roll = sub.read('intbe:16')
            yaw = sub.read('intbe:16')
            gyro_ts += sdur/rows
            gyro_temp.append(str(c)+','+str(gyro_ts)+','+str(pitch)+","+str(roll)+","+str(yaw))


    except (ReadError, ValueError) : return 'N/A'
    return None

#0xe437 - 4 bytes
def get_0xe437():
    k=sub.find('0xe437',bytealigned = True)
    if len(k) == 0 :
        dist = 'N/A'
        return dist
    try:
        sub.pos+=32
        rows = sub.read('int:32')
        sys.stdout.write ('\n0x0437 =' + str(rows))

    except (ReadError, ValueError) : return 'N/A'
    return None

#0xe447 - 4 bytes
def get_0xe447():
    k=sub.find('0xe447',bytealigned = True)
    if len(k) == 0 :
        dist = 'N/A'
        return dist
    try:
        sub.pos+=32
        rows = sub.read('int:32')
        sys.stdout.write ('    0x0447 =' + str(rows))

    except (ReadError, ValueError) : return 'N/A'
    return None

#0xe447 - 8 bytes - Changing!!!
def get_0xe409():
    k=sub.find('0xe409',bytealigned = True)
    if len(k) == 0 :
        dist = 'N/A'
        return dist
    try:
        sub.pos+=32

        #print ('0x0409 = ' + str(sub.read('int:32')) + '   '+ str(sub.read('int:32')))

    except (ReadError, ValueError) : return 'N/A'
    return None

#0xe416
def get_oss_table():
    global oss_ts
    k=sub.find('0xe416',bytealigned = True)
    if len(k) == 0 :
        return None
    try:
        sub.pos+=32
        rows = sub.read('int:32')
        sets = sub.read('int:32')
        if sets != 16: return None
        if rows <= 0: return None
        for i in range (rows):
            set=[]
            for k in range (int(sets/4)):
                #fn= 2**((1-float(sub.read('uint:16'))/65536)*8)
                #fn=round(fn,1)
                set.append(sub.read('int:32'))
                oss_ts+=sdur/rows
            #oss_temp.append(str(c)+'|'+str(set[0])+'|'+str(set[1])+'|'+str(set[2])+'|'+str(set[3])+'|'+str(set[4])+'|'+str(set[5])+'|'+str(set[6])+'|'+str(set[7]))


            oss_temp.append(str(c)+','+str(oss_ts)+','+str(set[0])+','+str(set[1])+','+str(set[2])+','+str(set[3]))
            #print(oss_temp)
            #print(set)
        #print()
        """
        for i in range(rows):
            oss_temp.append(str(c)+'|'+str(sub.read('int:32'))+'|'+str(sub.read('int:32'))+'|'+str(sub.read('int:32'))+'|'+str(sub.read('int:32')))
        """

    except (ReadError, ValueError) : return 'N/A'
    return None

def get_0xe423():
    global oss_ts
    k=sub.find('0xe423',bytealigned = True)
    if len(k) == 0 :
        return None
    try:
        sub.pos+=8*12
        rows = sub.read('int:32')
        sets = sub.read('int:32')
        #print(rows)
        #print(sets)
        if sets != 4: return None
        sset=[]
        for i in range (rows):
            set=[]
            for k in range (sets):
                #fn= 2**((1-float(sub.read('uint:16'))/65536)*8)
                #fn=round(fn,1)
                set.append(sub.read('int:32'))
                oss_ts+=sdur/rows
            sset.append(set)
            #oss_temp.append(str(c)+'|'+str(set[0])+'|'+str(set[1])+'|'+str(set[2])+'|'+str(set[3])+'|'+str(set[4])+'|'+str(set[5])+'|'+str(set[6])+'|'+str(set[7]))
        #print(sset)
        #print((str(c)+','+str(oss_ts)+','+str(set[0])+','+str(set[1])+','+str(set[2])+','+str(set[3])))
            #oss_temp.append(str(c)+','+str(oss_ts)+','+str(set[0])+','+str(set[1])+','+str(set[2])+','+str(set[3]))
            #print(oss_temp)
            #print(set)
        #print()
        """
        for i in range(rows):
            oss_temp.append(str(c)+'|'+str(sub.read('int:32'))+'|'+str(sub.read('int:32'))+'|'+str(sub.read('int:32'))+'|'+str(sub.read('int:32')))
        """

    except (ReadError, ValueError) : return 'N/A'
    return None

#0xe44b
def get_accel():
    global acc_ts
    k=sub.find('0xe44b',bytealigned = True)
    if len(k) == 0 :
        return None
    try:
        sub.pos+=32
        rows = sub.read('int:32')
        sets = sub.read('int:32')
        if rows <= 0:
            return None
        #os.system('cls')
        #sys.stdout.write ('\rFrame: '+str(c))
        for i in range(rows):
            #a1e = sub.read('int:4')
            x = sub.read('intbe:16')
            #a2e = sub.read('int:4')
            y = sub.read('intbe:16')
            #a3e = sub.read('int:4')
            z = sub.read('intbe:16')
            acc_ts+=sdur/rows
            #print("a1 =",round(float(a1*(10**a1e)),3), "a2 =",round(float(a2*(10**a2e)),3), "a3 =",round(float(a3*(10**a3e)),3))
            #print("a2 =",float(a2*(10**a2e)))
            #print("a3 =",float(a3*(10**a3e)))
            #gyro_temp.append(str(c)+'|'+str(float(a1*(10**a1e)))+"|"+str(float(a2*(10**a2e)))+"|"+str(float(a3*(10**a3e))))
            acc_temp.append(str(c)+','+str(acc_ts)+','+str(x)+","+str(y)+","+str(z))
            #print (b1,b2,b3)


    except (ReadError, ValueError) : return 'N/A'
    return None

#

def getss():
#SHUTTER SPEED TAG = 0x8109, 2 parts by 4 bytes
    k = sub.find('0x810900',bytealigned = True)
    if len(k) == 0 :
        ss = 'N/A'
        return ss
    try:
        sub.pos+=32
        ss1 = sub.read(32).uint
        ss2 = sub.read(32).uint
    except (ReadError, ValueError) : return 'N/A'
    ss = str(ss1) + '/' +str(ss2)
    return str(ss)

def getiso():
#ISO TAG = 0x810b,
    k = sub.find('0x8115',bytealigned = True)
    if len(k) == 0:
        k = sub.find('0x810b00',bytealigned = True)
    if len(k) == 0:
        iso = 'N/A'
        return iso
    try:
        sub.pos+=32
        iso = sub.read(16).uint
    except (ReadError, ValueError, UnicodeDecodeError) : return 'N/A'
    return str(iso)

def getdb():
    k = sub.find('0x810a00',bytealigned = True)
    if len(k) == 0:
        db = 'N/A'
        return db
    sub.pos+=32
    db = sub.read(16).uint/100
    return str(db)

def getdz():
    k = sub.find('0x810c00',bytealigned = True)
    if len(k) == 0:
        dz = 'N/A'
        return dz
    sub.pos+=32

    dz = float(sub.read(16).uint)/100
    return str(dz)

def getwbmode():
    k = sub.find('0x810d',bytealigned = True)
    if len(k) == 0:
        wb = 'N/A'
        return wb
    try:
        sub.pos+=32
        wb = sub.read(8).int
        if wb == 0:
            wb = 'Man'
        elif wb == 1:
            wb = 'Auto'
        elif wb == 2:
            wb = 'Hold'
        elif wb == 3:
            wb = 'One Push'
    except (ReadError, ValueError, UnicodeDecodeError) : return 'N/A'
    return str(wb)

def getaf():
    k = sub.find('0x810100',bytealigned = True)
    if len(k) == 0:
        af = 'N/A'
        return af
    sub.pos+=32
    af = sub.read(8).int
    if af == 0:
        af = 'MF'
    elif af == 1:
        af = 'AF Center'
    elif af == 2:
        af = 'AF Whole'
    elif af == 3:
        af = 'AF Multi'
    elif af == 4:
        af = 'AF Spot'
    return str(af)

def gettime():
    k = sub.find('0xe304',bytealigned = True)
    if len(k) == 0:
        time = 'N/A'
        return time
    try:
        sub.pos+=40
        time = str(sub.read(16).hex)+'/'+str(sub.read(8).hex)+'/'+str(sub.read(8).hex)+' '+str(sub.read(8).hex)+':'+str(sub.read(8).hex)+':'+str(sub.read(8).hex)
    except (ReadError, UnicodeDecodeError) : return 'N/A'
    return str(time)


def getpasm():
    k = sub.find('0x810000',bytealigned = True)
    if len(k) == 0:
        ae = 'N/A'
        return ae
    sub.pos+=32
    ae = sub.read(16*8).hex
    if ae ==   '060e2b340401010b0510010101010000' : ae = 'Exp.mode: M '
    elif ae == '060e2b340401010b0510010101020000' : ae = 'Exp.mode: AUTO'
    elif ae == '060e2b340401010b0510010101030000' : ae = 'Exp.mode: GAIN'
    elif ae == '060e2b340401010b0510010101040000' : ae = 'Exp.mode: A'
    elif ae == '060e2b340401010b0510010101050000' : ae = 'Exp.mode: S'
    else : ae = 'N/A'
    return ae

def getge():
    k = sub.find('0x321000',bytealigned = True)
    if len(k) == 0:
        ge = 'N/A'
        return ge
    try:
        sub.pos+=32
        ge = sub.read(16*8).hex
        if ge ==   '060e2b34040101010401010101020000' : ge = 'Gamma: rec709'
        elif ge == '060e2b34040101010401010101030000' : ge = 'Gamma: SMPTE ST 240M'
        elif ge == '060e2b340401010d0401010101080000' : ge = 'rec709-xvycc'
        elif ge == '060e2b34040101060e06040101010602' : ge = 'Still'
        elif ge == '060e2b34040101060e06040101010301' : ge = 'Cine1'
        elif ge == '060e2b34040101060e06040101010302' : ge = 'Cine2'
        elif ge == '060e2b34040101060e06040101010303' : ge = 'Cine3'
        elif ge == '060e2b34040101060e06040101010304' : ge = 'Cine4'
        elif ge == '060e2b34040101060e06040101010508' : ge = 'S-Log2'
        elif ge == '060e2b34040101060e06040101010605' : ge = 'S-Log3-Cine'
        elif ge == '060e2b34040101060e06040101010604' : ge = 'S-Log3'
        elif ge == '060e2b340401010d04010101010b0000' : ge = 'Rec2100-HLG'
        else :
            ge = 'Gamma: Unkn/Custom'

        sub.pos+=32
        cp = sub.read(16*8).hex
        if cp == '060e2b34040101060401010103030000' : ge = ge + '/rec709'
        elif cp == '060e2b34040101060e06040101030103' : ge = ge + '/S-Gamut'
        elif cp == '060e2b34040101060e06040101030104' : ge = ge + '/S-Gamut3'
        elif cp == '060e2b34040101060e06040101030105' : ge = ge + '/S-Gamut3.Cine'
        elif cp == '060e2b340401010d0401010103040000' : ge = ge + '/rec2020'
        else :
            ge = ge + '/ColorSpace Unkn/Custom'
    except (ReadError, ValueError) : return 'N/A'
    return ge

'''
GPS tags

0x8500 - 4 bytes - gps version - 2.2.0.0 (02020000)
0x8501 - 1 byte - LatitudeRef - N (4e)
0x8502 - 18h bytes - Latitude - [4]/[4]:[4]/[4]:[4]/[4] = 09:09:09.123
0x8503 - 1 byte - LongtitudeRef - E (45)
0x8504 - 18h bytes - Longtitude - [4]/[4]:[4]/[4]:[4]/[4] = 09:09:09.123
0x8505 - 1 byte - AltitudeRef  (equal to 1)
0x8506 - 8 bytes - Altitude (meters) ([4]/[4]???). Second [4] almost always = 1000 dec
0x8507 - 18h bytes - Timestamp - [4]/[4]:[4]/[4]:[4]/[4] = 09:09:09.123
0x8509 - 1 byte - STATUS - 'A' (if GPS not acquired, = 'V')
0x850a - 1 byte - MeasureMode - (2 = 2D, 3 = 3D)
0x850b - 8 bytes - DOP ([4]/[4]???). Second [4] almost always = 1000 dec
read 0x850c -  1 byte - SpeedRef (K = km/h, M = mph, N = knots)
read 0x850d - 8 bytes ([4]/[4]???) - SPEED
read 0x850e - 1 byte - TrackRef (Direction Reference, T = True direction, M = Magnetic direction)
read 0x850f - Direction 8 bytes ([4]/[4]???) (degrees from 0.0 to 359.99)
0x8512 - 6 bytes - MapDatum  - 57 47 53 2D 38 34 (WGS-84)
0x851d - 0a bytes - string (2018:10:30)

used in GPX:
lat (calculated from latref and lat)
lon (calculated from lonref and lon)
time (timestamp = date+timestamp in UTZ format)
MeasureMode
speed (in GPX 1.0 only!)
altitude (calculated from altref and alitude)
DOP (?HDOP, VDOP, PDOP?)


'''

def getgps(old_dt):
#    k = sub.find('0x851200',bytealigned = True)
#    if len(k) == 0:
#        gps = 'N/A'
#        return gps

    try:
        k = sub.find('0x85000004',bytealigned = True)
        if len(k) == 0:
            return 'N/A', old_dt

        sub.pos+=32
        #read 0x850000 - GPS Ver
        gpsver = sub.read(4*8)

        sub.pos+=32
        #read 0x8501 - Latitude Ref (N or S)
        latref = BitArray(sub.read(8))
        latref = latref.tobytes().decode('utf-8')
        sub.pos+=32
        # read 0x8502 - latiture (6 chunks)
        l1 = sub.read(4*8).uint
        l2 = sub.read(4*8).uint
        l3 = sub.read(4*8).uint
        l4 = sub.read(4*8).uint
        l5 = sub.read(4*8).uint
        l6 = sub.read(4*8).uint

        if ( l2 == 0 or l4 == 0 or l6 == 0):
            return 'N/A', old_dt

        #write latitute string for text output
        lat = str(l1/l2) + '°' + str(l3/l4) + "'" + str(float(l5)/float(l6)) + '"'
        latdd = round((float(l1)/float(l2) + (float(l3)/float(l4))/60 + (float(l5)/float(l6)/(60*60)) * (-1 if latref in ['W', 'S'] else 1)), 7)

        sub.pos+=32
        #read 0x8503 - longtitude ref (E or W)
        lonref = BitArray(sub.read(8))
        lonref = lonref.tobytes().decode('utf-8')
        # read 0x8504 - lontgiture (6 chunks)
        sub.pos+=32
        l1 = sub.read(4*8).uint
        l2 = sub.read(4*8).uint
        l3 = sub.read(4*8).uint
        l4 = sub.read(4*8).uint
        l5 = sub.read(4*8).uint
        l6 = sub.read(4*8).uint

        if ( l2 == 0 or l4 == 0 or l6 == 0):
            return 'N/A', old_dt

        #write latitute string for text output
        lon = str(float(l1)/float(l2)) + '°' + str(float(l3)/float(l4)) + "'" + str(float(l5)/float(l6)) + '"'
        londd = round((float(l1)/float(l2) + float(l3)/float(l4)/60 + (float(l5)/float(l6)/(60*60)) * (-1 if lonref in ['W', 'S'] else 1)), 7)
        k = sub.find('0x85050001',bytealigned = True)
        if len(k) != 0 :
            sub.pos+=32
            #read 0x8505 - 1 bytes = AltitudeRef (0 = above sea level, 1 = below sea level)
            x8505 = sub.read (8).uint

            sub.pos+=32
            #read 0x8506 - 8 bytes ([4]/[4]) - Altitude
            x8506_1 = sub.read(4*8).uint
            x8506_2 = sub.read(4*8).uint

            x8506 = str(float(x8506_1)/float(x8506_2))
        else : x8505 = None

        sub.pos+=32
        # read 0x8507 - timestamp (6 chunks)
        l1 = sub.read(4*8).uint
        l2 = sub.read(4*8).uint
        l3 = sub.read(4*8).uint
        l4 = sub.read(4*8).uint
        l5 = sub.read(4*8).uint
        l6 = sub.read(4*8).uint
        if ( l2 == 0 or l4 == 0 or l6 == 0):
            return 'N/A', old_dt
        #write timestamp for text output (hh:mm:ss.xxx)
        gpsts = str(int(float(l1)/float(l2))).zfill(2) + ':' + str(int(float(l3)/float(l4))).zfill(2) + ":" + str(int(float(l5)/float(l6))).zfill(2)
        #print (gpsts)

        sub.pos+=32
        #read 0x8509 - GPS fix STATUS (not used yet)
        gpsfix = BitArray(sub.read(8))
        gpsfix = gpsfix.tobytes().decode('utf-8')

        sub.pos+=32
        # read 0x850a - GPS Measure mode (2 = 2D, 3 = 3D) - not used yet
        gpsmeasure = BitArray(sub.read(8))
        gpsmeasure = gpsmeasure.tobytes().decode('utf-8')

        sub.pos+=32
        #read 0x850b -  8 bytes ([4]/[4]) -- DOP -not used yet
        x850b_1 = sub.read(4*8).uint
        x850b_2 = sub.read(4*8).uint

        x850b = str(float(x850b_1)/float(x850b_2))

        k = sub.find('0x850c0001',bytealigned = True)
        if len(k) != 0 :
            sub.pos = k[0] + 32
            #read 0x850c -  1 byte - SpeedRef (K = km/h, M = mph, N = knots)
            x850c = BitArray(sub.read(8))
            x850c = x850c.tobytes().decode('utf-8')
            sub.pos+=32
            #read 0x850d - 8 bytes ([4]/[4]???) - SPEED
            x850d_1 = sub.read(4*8).uint
            x850d_2 = sub.read(4*8).uint

            x850d = round(float(x850d_1)/float(x850d_2),2)
        else : x850d = 'N/A'

        k = sub.find('0x850e0001',bytealigned = True)
        if len(k) != 0 :
            sub.pos = k[0] + 32
            #read 0x850e - 1 byte - TrackRef (Direction Reference, T = True direction, M = Magnetic direction)
            x850e = BitArray(sub.read(8))
            x850e = x850e.tobytes().decode('utf-8')
            sub.pos+=32
            #read 0x850f - Course 8 bytes ([4]/[4]) (degrees from 0.0 to 359.99)
            x850f_1 = sub.read(4*8).uint
            x850f_2 = sub.read(4*8).uint

            x850f = round(float(x850f_1)/float(x850f_2),2)
        else : x850f = 'N/A'

        #write full lat + lon + timestamp for text output

        if latref == None or lonref == None : gps = 'N/A'
        else :
            gps = lat + str(latref) + ' ' + lon + str(lonref) + ' ' + gpsts
        # debug
        #gps = gps + '\n' +str(x8505) + ' ' + str(x8506) + ' ' + str(gpsfix) + ' ' + str(gpsmeasure) + ' ' + str(x850b) + ' ' + str(x850c) + ' ' + str(x850d) + ' ' + str(x850e) + ' ' + str(x850f)
        if x850d != 'N/A' or x850f != 'N/A' :
            gps = gps + '\n' 'Speed: ' + str(x850d) + 'km/h   Course: ' + str(x850f)

        k = sub.find('0x851d000a',bytealigned = True)
        if len(k) == 0:
            return 'N/A', old_dt
        sub.pos = k[0] + 32
        gpxdate = BitArray(sub.read(8*10))
        gpxdate = gpxdate.tobytes().decode('utf-8')
        gpxdate = gpxdate.replace(':','-')
        gpxdate = gpxdate + 'T' + gpsts + 'Z'
        dt = datetime.strptime(gpxdate, '%Y-%m-%dT%H:%M:%SZ')

        #print (lat,lon, x850d, x850f)

        #write GPX.

        if (args.gpx and 'ExifGPS'.encode() in exifchk) and old_dt < dt.timestamp() :
            point_time = datetime(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second,
                                  tzinfo=timezone.utc)
            if x8505 != None:
                gpx_point = gpxpy.gpx.GPXTrackPoint(latdd, londd, position_dilution = x850b,
                    elevation=(float(x8506) * (-1 if x8505 == 1 else 1)), time=point_time)
            else :
                gpx_point = gpxpy.gpx.GPXTrackPoint(latdd, londd, position_dilution = x850b,
                    time=point_time)
            gpx_point.type_of_gpx_fix = (gpsmeasure + 'd')
            gpx_segment.points.append(gpx_point)

            # TrackPointExtension: speed (m/s) and course (deg)
            root = mod_etree.Element('{' + GPXTPX_NS + '}TrackPointExtension')
            subnode1 = mod_etree.SubElement(root, '{' + GPXTPX_NS + '}speed')
            subnode2 = mod_etree.SubElement(root, '{' + GPXTPX_NS + '}course')
            if x850d != 'N/A' and x850c == 'K':
                subnode1.text = str(round(x850d_1/x850d_2/3.6,2))
            elif x850d != 'N/A' and x850c == 'M':
                subnode1.text = str(round(x850d_1/x850d_2/2.23694,2))
            elif x850d != 'N/A' and x850c == 'N':
                subnode1.text = str(round(x850d_1/x850d_2/1.94384,2))

            if x850f != 'N/A' :
                subnode2.text = str(x850f)
            if x850d != 'N/A' or x850f != 'N/A' :
                gpx_point.extensions.append(root)
            old_dt = dt.timestamp()

    except (ReadError, UnicodeDecodeError) : return 'N/A', old_dt

    return gps, old_dt

def sampletime (ssec,sdur):
    sec = timedelta(seconds=float(ssec))
    delta = timedelta(seconds=float(sdur))
    d = datetime(1,1,1) + sec
    de = d+delta
    d=str(d).split(' ',1)[1]
    d=d.replace('.',',')
    de=str(de).split(' ',1)[1]
    de=de.replace('.',',')
    if len(d) == 8: d = d + ',000000'
    if len(de) == 8: de = de + ',000000'
    result =  d[:-3] + ' --> ' + de[:-3]
    return result

def opt_sidecar():
    print ('Extracting sidecar...')
    pos = s.find('0x3C3F786D6C',bytealigned=True)
    if pos == ():
        print ('Error: No embedded Non-Realtime Metadata XML part found in file!')
        return
    endpos = s.find('0x3C2F4E6F6E5265616C54696D654D6574613E',bytealigned=True)
    if endpos == ():
        print ('Error: End of Non-Realtime Metadata XML part not found in file!')
        return
    sidecar = s[pos[0]:(endpos[0]+18*8)]
    with open(base+'.XML', 'wb') as f:
        sidecar.tofile(f)
    print ('Sidecar XML created: ' + base+'.XML')

def opt_muxmkv():
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None :
        print ('')
        print ('Error: ffmpeg not found in PATH. MuxMKV operation skipped.')
        return
    print ('Muxing new file with built-in subtitle')
    f = (base+'.srt')
    fout = (base+'_sub.mkv')
    subprocess.call([ffmpeg,'-i',F,'-i',f,'-c','copy','-c:s','srt','-hide_banner','-y',fout]) #ccopy,cs,

def rx_first(rx, buf, what):
    """First regex match in buf or exit with a clear error."""
    found = rx.findall(buf)
    if len(found) == 0:
        print ('Error: no non-realtime metadata entry "%s" found in file.' % what)
        print ('       Is it an original Sony XAVC S clip (not re-encoded/concatenated)?')
        sys.exit(1)
    return found[0]


#Main Program###

if not os.path.exists(args.infile) :
    print ('Error! Given input file name not found! Please check path given in CMD or set in script code!')
    sys.exit()

F = args.infile
base = os.path.splitext(F)[0]  # output files use same name: .srt .GPX .XML .csv .mkv

print ('Opened file ' + F)

print ('Analyzing...')
s = ConstBitStream(filename=F)
print(s[32:96])
if s[32:96] != '0x6674797058415643' :
    print ('No XAVC type tag detected. Please user original XAVC MP4 file. Exiting.')
    sys.exit()

### Get filesize ###
filesize = os.path.getsize(F)

#check for mdat atom tag
sampl_check = s.find('0x6D646174000000', bytealigned=True)
if len(sampl_check) != 0:
    #s.bytepos+=13
    #sampl_string = s.read(4*8)
    sampl_string = '0x001C0100'
else:
    print ('No mdat tags detected. Probably you have corrupted XAVC file. Exiting.')
    sys.exit()

all_the_data = open(F,'rb')
offset = max(0, int(filesize/mmap.ALLOCATIONGRANULARITY) - 10) * mmap.ALLOCATIONGRANULARITY

m = mmap.mmap(all_the_data.fileno(),0,access=mmap.ACCESS_READ, offset = int(offset))
pattern = b'Duration value="(.*?)"'#    .*?formatFps="(.*?)".*?Device manufacturer="(.*?)".*?modelName="(.*?)"'
rx = re.compile(pattern, re.IGNORECASE|re.MULTILINE|re.DOTALL)
duration = rx_first(rx, m, 'Duration')

pattern = b'Device manufacturer="(.*?)"'#    .*?formatFps="(.*?)".*?Device manufacturer="(.*?)".*?modelName="(.*?)"'
rx = re.compile(pattern, re.IGNORECASE|re.MULTILINE|re.DOTALL)
vendor = rx_first(rx, m, 'Device manufacturer')

pattern = b'modelName="(.*?)"'#    .*?formatFps="(.*?)".*?Device manufacturer="(.*?)".*?modelName="(.*?)"'
rx = re.compile(pattern, re.IGNORECASE|re.MULTILINE|re.DOTALL)
modelname = rx_first(rx, m, 'modelName')

pattern = b'Group name="(.*?)"'#    .*?formatFps="(.*?)".*?Device manufacturer="(.*?)".*?modelName="(.*?)"'
rx = re.compile(pattern, re.IGNORECASE|re.MULTILINE|re.DOTALL)
exifchk = rx.findall(m)



s_tail = ConstBitStream(filename=F, offset = offset*8) # tail window stream
# Get mdhd
pos = s_tail.rfind('0x6D646864',bytealigned=True)
s_tail.read(32).hex
v = s_tail.read(8).uint
s_tail.read(24).hex
if v == 0:
    s_tail.read(32).uint
else: s_tail.read(64).uint
if v == 0:
    s_tail.read(32).uint
else: s_tail.read(64).uint
ts = s_tail.read(32).uint #i.e. 30000

if v == 0:
    tdur = s_tail.read(32).uint
else: tdur = s_tail.read(64).uint

#Get stts - 0x73747473
pos = s_tail.rfind('0x73747473',bytealigned=True)
s_tail.read(32).hex
v = s_tail.read(8).uint
s_tail.read(24).uint
s_tail.read(32).uint
s_tail.read(32).uint
sd = s_tail.read(32).uint
sdur = float(sd)/float(ts) #each frame duration


print ('Model Name:', vendor.decode(), modelname.decode())
print ('Video duration (frames):', duration.decode())
print ('Framerate:', float(ts)/float(sd))
print ('Video duration (sec):', float(duration.decode())/(float(ts)/float(sd)))
if not args.gpx:
    if 'ExifGPS'.encode() in exifchk : print ('ExifGPS group detected in non-realtime meta-data section. GPX Track search and extraction possible with "-gpx" argument.')
if args.gpx and 'ExifGPS'.encode() in exifchk : print ('"-gpx" argument specified. Will try to find & extract GPX track.')
if args.sens: print ('"-sens" argument specified. Will try to decode and write embedded gyro/accel/OSS sensors tables if they are in file.')

if args.sidecar == True:
    opt_sidecar()

all_the_data.close()

if args.check :
    print ('XAVC S file check completed')
    sys.exit()

### NRT_Acquire END ###

print ('Processing...')

if args.gpx and 'ExifGPS'.encode() in exifchk :

    gpx = gpxpy.gpx.GPX()
    # Create first track in our GPX:
    gpx_track = gpxpy.gpx.GPXTrack(name='Trackname')
    gpx.tracks.append(gpx_track)

    # Create first segment in our GPX track:
    gpx_segment = gpxpy.gpx.GPXTrackSegment()
    gpx_track.segments.append(gpx_segment)


    gpx.nsmap = {'gpxtpx': GPXTPX_NS}


#GPX EXT TEST AREA - to delete
"""
    namespace = '{gpx.py}'
    nsmap = {'gpxtpx' : namespace[1:-1]}
    root = mod_etree.Element(namespace + 'TrackPointExtension')
    #root.text = ''
    #root.tail = ''

    subnode1 = mod_etree.SubElement(root, namespace + 'speed')
    subnode1.text=''
    subnode1.tail=''
    subnode3 = mod_etree.SubElement(root, namespace + 'course')
    subnode3.text=''
    subnode3.tail=''

    gpx.nsmap = nsmap
"""
#GPX EXT TEST AREA

ssec = 0
k=0
offset = 0
old_dt = 0

if modelname.decode() in ('DSC-RX0M2','ILCE-7RM4','DSC-RX100M7','ILCE-6600','MODEL-NAME', 'ILCE-9M2','ILCE-7SM3','ILCE-7C','ILCE-1','ZV-1','ILME-FX3'):
    block_length = 1024*8*3
    if not args.sens:
        print ('You have camera model with 3072 bytes RTMD blocks. They may contain also gyro/accel/oss_sensor data from built-in sensors. Try use "-sens" parameter to find&extract them.')
else:
    block_length = 1024*8

f = io.StringIO()

for c in range(int(duration)):
    samples = (s.find(sampl_string, start = offset, bytealigned=True))
    if len(samples) == 0:
        print ('\nWarning: no more RTMD samples found in file (frame %d of %s), stopping.' % (c + 1, duration.decode()))
        break
    offset = samples[0] + block_length
    i = samples[0]
    sub = s[i:(i+block_length)]

    #skip if no XAVC S timestamp tag in block :
    if '0xe3040008' not in sub :
        """
        c+=1
        f.write (str(c) +'\n')
        f.write (str(sampletime(ssec,sdur)) + '\n')
        f.write ('Frame: ' + str(c) + '/' + duration.decode() + '\n') #removed ('Model: ' + vendor + ' ' + modelname + ' |)
        f.write (ae +'  ' + iso + '  Gain: ' + str(db) +'db' + '  F' + str(fn) + '  Shutter: ' + str(ss) + '\n')
        f.write ('WB mode: '+ str(wb) + '  |  AF mode: ' + str(af) + '\n')
        if dist != 'N/A' :
            f.write ('Focus Distance: ' + dist + '\n') #'D.zoom: '+dz+'x '+ + '  ' + ge
        if gps[0] != 'N/A' :
            #print (gps)
            f.write ('GPS: ' + gps[0] + '\n')
        if ge != 'N/A' :
            f.write (ge  + '\n')
        #f.write (time + '\n')
        f.write ('\n')
        if gps[0] != 'N/A' :
            old_dt = gps[1]
        ssec=ssec+sdur
        """
        continue
    fn = getfn()
    dist=getdist()
    if args.sens:
        #get_0xe409()
        get_0xe423()
        get_gyro()
        get_accel()
        get_oss_table()
        #get_0xe437()
        #get_0xe447()
    ss=  getss()
    iso= getiso()
    if iso == 'N/A':
        iso = ''
    else:
        iso = 'ISO: ' + str(iso)

    db = getdb()
    #dz = getdz() --- digital zoom (turned off now)
    ae=  getpasm()
    if ae == 'N/A':
        ae = ''
    wb=  getwbmode()
    af=  getaf()
    time = gettime()
    ge = getge()
    if (args.gpx and 'ExifGPS'.encode() in exifchk) :
        gps = getgps(old_dt)
    else : gps = ('N/A', old_dt)
    c+=1
    f.write (str(c) +'\n')
    f.write (str(sampletime(ssec,sdur)) + '\n')
    if args.timeonly:
        f.write (str(time) + '\n')
    else:
        f.write ('Frame: ' + str(c) + '/' + duration.decode() + '\n') #removed ('Model: ' + vendor + ' ' + modelname + ' |)
        f.write (ae +'  ' + iso + '  Gain: ' + str(db) +'db' + '  F' + str(fn) + '  Shutter: ' + str(ss) + '\n')
        f.write ('WB mode: '+ str(wb) + '  |  AF mode: ' + str(af) + '\n')
        if dist != 'N/A' :
            f.write ('Focus Distance: ' + dist + '\n') #'D.zoom: '+dz+'x '+ + '  ' + ge
        if gps[0] != 'N/A' :
            f.write ('GPS: ' + gps[0] + '\n')
        if ge != 'N/A' :
            f.write (ge  + '\n')
        #f.write (time + '\n') - timestamp (swiched off)
    f.write ('\n')

    if gps[0] != 'N/A' :
        #print (gps)
        old_dt = float(gps[1])
    ssec=ssec+sdur
    sys.stdout.write ('\rProcessed ' + str(c) + ' frames of ' + str(duration.decode()) + '   (' + str(round(samples[0]/8/(1000**2))) + 'MB  of ' + str(round(filesize/(1000**2))) + 'MB)')
    sys.stdout.flush()

    if os.name == 'nt':
        if msvcrt.kbhit() and (msvcrt.getch() == b'\x1b'):
            print ('\n \n Aborted! Saving processed data...')
            break

""" This code to be used for non-windows OS, not FINISHED!!!
    else:
        dr,dw,de = select([sys.stdin], [], [], 0)
        kbinter = sys.stdin.read(1)
        if ord(kbinter) == 27:
            print ('\n \n Aborted! Saving processed data...')
            break
"""

with open(base+'.srt', 'w', encoding='utf-8') as outfile:
    outfile.write(f.getvalue())

f.close()

print ('\nLast frame processed:', c)
print ('Success! SRT file created: ' + base+'.srt')


#print (gps)

if gps[0] == "N/A":
    print("No GPS data found.")

else:
    if args.gpx and 'ExifGPS'.encode() in exifchk:
        print ('Writting GPX file')
        #print ('Created GPX:', gpx.to_xml())
        with open(base+'.GPX', 'w', encoding='utf-8') as outfile:
            outfile.write(gpx.to_xml('1.1'))
        print ('Finished writting GPX file:', base+'.GPX')

if args.sens:
    if len(gyro_temp) != 1:
        sys.stdout.write ('Gyroscope sensor data detected. Writting to CSV file... ')
        with open(base+'_gyro.csv', 'w', encoding='utf-8', newline='') as outfile:
            for line in gyro_temp:
                outfile.write(line+'\n')
        sys.stdout.write ('Done\n')
    else: print("No gyroscope data detected")

    if len(acc_temp) != 1:
        sys.stdout.write ('Accelerometer sensor data detected. Writting to CSV file... ')
        with open(base+'_accel.csv', 'w', encoding='utf-8', newline='') as outfile:
            for line in acc_temp:
                outfile.write(line+'\n')
        sys.stdout.write ('Done\n')
    else: print("No accel data detected")

    if len(oss_temp) != 1:
        sys.stdout.write ('Internal OSS sensor data detected. Writting to CSV file... ')
        with open(base+'_oss_data.csv', 'w', encoding='utf-8', newline='') as outfile:
            for line in oss_temp:
                outfile.write(line+'\n')
        sys.stdout.write ('Done\n')
    else: print("No OSS sensor data detected")

if args.muxmkv:
    opt_muxmkv()
sys.exit()
