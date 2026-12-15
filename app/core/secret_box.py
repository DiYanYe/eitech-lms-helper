"""Windows DPAPI CurrentUser。输出缓冲区由系统分配，调用者负责释放。"""
import ctypes as ct
from ctypes.wintypes import BOOL, DWORD, LPCWSTR


class SecretBoxError(Exception):
    """DPAPI 加解密失败。"""


class _Blob(ct.Structure):
    _fields_ = [("size", DWORD), ("data", ct.c_void_p)]


_protect = ct.windll.crypt32.CryptProtectData
_unprotect = ct.windll.crypt32.CryptUnprotectData
for func, description in ((_protect, LPCWSTR), (_unprotect, ct.POINTER(LPCWSTR))):
    func.argtypes = [ct.POINTER(_Blob), description, ct.c_void_p, ct.c_void_p, ct.c_void_p, DWORD, ct.POINTER(_Blob)]
    func.restype = BOOL
_free = ct.windll.kernel32.LocalFree
_free.argtypes = [ct.c_void_p]
_free.restype = ct.c_void_p


def _crypt(func, data, description=None):
    if not isinstance(data, bytes):
        raise TypeError("DPAPI 需要 bytes")
    buf = ct.create_string_buffer(data)
    src, dst = _Blob(len(data), ct.addressof(buf)), _Blob()
    if not func(ct.byref(src), description, None, None, None, 1, ct.byref(dst)):  # CRYPTPROTECT_UI_FORBIDDEN
        raise SecretBoxError(f"{func.__name__} 失败（GetLastError={ct.GetLastError()}）")
    try:
        return ct.string_at(dst.data, dst.size)
    finally:
        _free(dst.data)


def dpapi_encrypt(data: bytes) -> bytes:
    return _crypt(_protect, data, "eitech-lms-cookies")


def dpapi_decrypt(blob: bytes) -> bytes:
    return _crypt(_unprotect, blob)
