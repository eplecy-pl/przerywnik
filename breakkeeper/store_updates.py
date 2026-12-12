"""Use the Windows Runtime Store API directly in the packaged desktop app."""
from __future__ import annotations

import ctypes
import os
import time
import webbrowser
from contextlib import ExitStack
from tkinter import TclError
from typing import Callable
from uuid import UUID

from .win_utils import current_package_family_name
from .window_placement import root_window_handle

_STORE_ID = "9MXP09JQBMN9"
_STORE_URI = f"ms-windows-store://pdp/?ProductId={_STORE_ID}"
_STORE_WEB_URL = f"https://apps.microsoft.com/detail/{_STORE_ID}"
_POLL_INTERVAL_MS = 250
_TIMEOUT_SECONDS = 30

_HRESULT = ctypes.c_int32
_PTR = ctypes.c_void_p
_UINT32 = ctypes.c_uint32
_GUID = ctypes.c_uint32 * 4
_STORE_CONTEXT_STATICS = _GUID.from_buffer_copy(UUID("9c06ee5f-15c0-4e72-9330-d6191cebd19c").bytes_le)
_INITIALIZE_WITH_WINDOW = _GUID.from_buffer_copy(UUID("3e68d4bd-7135-4d10-8018-9fb6d9f33fa1").bytes_le)
_ASYNC_INFO = _GUID.from_buffer_copy(UUID("00000036-0000-0000-c000-000000000046").bytes_le)
_STARTED = 0
_COMPLETED = 1


def _check_hresult(result):
    if result < 0:
        raise OSError(f"Microsoft Store WinRT call failed (0x{result & 0xFFFFFFFF:08X})")


def _com_call(interface, slot, result_type, parameter_types, *args):
    if not interface:
        raise OSError("Microsoft Store returned an empty interface pointer")
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(_PTR)))[0]
    method = ctypes.WINFUNCTYPE(result_type, _PTR, *parameter_types)(vtable[slot])
    return method(interface, *args)


def _invoke(interface, slot, parameter_types=(), *args):
    _check_hresult(_com_call(interface, slot, _HRESULT, parameter_types, *args))


def _get(interface, slot, result_type, parameter_types=(), *args):
    result = result_type()
    _invoke(interface, slot, (*parameter_types, ctypes.POINTER(result_type)), *args, ctypes.byref(result))
    return result.value


def _own(stack, interface):
    if not interface:
        raise OSError("Microsoft Store returned an empty interface pointer")
    stack.callback(_com_call, interface, 2, _UINT32, ())  # IUnknown::Release
    return interface


class _StoreUpdateQuery:
    def __init__(self, hwnd):
        self._combase = ctypes.WinDLL("combase")
        combase = self._combase
        combase.RoInitialize.argtypes = [_UINT32]
        combase.RoInitialize.restype = _HRESULT
        combase.RoUninitialize.argtypes = []
        combase.RoUninitialize.restype = None
        combase.WindowsCreateString.argtypes = [ctypes.c_wchar_p, _UINT32, ctypes.POINTER(_PTR)]
        combase.WindowsCreateString.restype = _HRESULT
        combase.WindowsDeleteString.argtypes = [_PTR]
        combase.WindowsDeleteString.restype = _HRESULT
        combase.WindowsGetStringRawBuffer.argtypes = [_PTR, ctypes.POINTER(_UINT32)]
        combase.WindowsGetStringRawBuffer.restype = ctypes.c_wchar_p
        combase.RoGetActivationFactory.argtypes = [_PTR, ctypes.POINTER(_GUID), ctypes.POINTER(_PTR)]
        combase.RoGetActivationFactory.restype = _HRESULT

        with ExitStack() as stack:
            _check_hresult(combase.RoInitialize(0))  # RO_INIT_SINGLETHREADED
            stack.callback(combase.RoUninitialize)
            with ExitStack() as setup:
                context = self._create_context(setup, hwnd)
                # IStoreContext::GetAppAndOptionalStorePackageUpdatesAsync
                self._operation = _own(stack, _get(context, 23, _PTR))
                self._info = _own(stack, _get(self._operation, 0, _PTR, (ctypes.POINTER(_GUID),), ctypes.byref(_ASYNC_INFO)))
            self._resources = stack.pop_all()

    def _create_context(self, resources, hwnd):
        combase = self._combase
        runtime_class = "Windows.Services.Store.StoreContext"
        name, factory = _PTR(), _PTR()
        _check_hresult(combase.WindowsCreateString(runtime_class, len(runtime_class), ctypes.byref(name)))
        try:
            _check_hresult(combase.RoGetActivationFactory(name, ctypes.byref(_STORE_CONTEXT_STATICS), ctypes.byref(factory)))
        finally:
            combase.WindowsDeleteString(name)
        # IStoreContextStatics::GetDefault; IUnknown::QueryInterface.
        context = _own(resources, _get(_own(resources, factory), 6, _PTR))
        window_init = _own(resources, _get(context, 0, _PTR, (ctypes.POINTER(_GUID),), ctypes.byref(_INITIALIZE_WITH_WINDOW)))
        _invoke(window_init, 3, (_PTR,), hwnd)  # IInitializeWithWindow::Initialize
        return context

    def status(self):
        return _get(self._info, 7, ctypes.c_int32)  # IAsyncInfo::Status

    def has_update(self, family_name):
        with ExitStack() as results:
            updates = _own(results, _get(self._operation, 8, _PTR))  # IAsyncOperation::GetResults
            size = _get(updates, 7, _UINT32)  # IVectorView::Size
            for index in range(size):
                with ExitStack() as update_refs:
                    update = _own(update_refs, _get(updates, 6, _PTR, (_UINT32,), index))  # GetAt
                    package = _own(update_refs, _get(update, 6, _PTR))  # IStorePackageUpdate::Package
                    identity = _own(update_refs, _get(package, 6, _PTR))  # IPackage::Id
                    family = _get(identity, 13, _PTR)  # IPackageId::FamilyName (HSTRING)
                    try:
                        name = self._combase.WindowsGetStringRawBuffer(family, None)
                        if name and name.casefold() == family_name.casefold():
                            return True
                    finally:
                        self._combase.WindowsDeleteString(family)
        return False

    def close(self, *, finished=False):
        resources, self._resources = self._resources, None
        if resources is None:
            return
        try:
            # IAsyncInfo::Close is only valid in a terminal state.
            _invoke(self._info, 10 if finished else 9)
        except OSError:
            pass
        finally:
            resources.close()


def check_store_update(root, callback: Callable[[bool | None], None]) -> None:
    """Deliver the Store's answer on the Tk thread, with None for unavailable."""
    def start():
        try:
            family = current_package_family_name()
            hwnd = root_window_handle(root.winfo_id()) if family else 0
            query = _StoreUpdateQuery(hwnd) if hwnd else None
        except (AttributeError, OSError, TclError):
            query = None
        if query is None:
            callback(None)
            return

        deadline = time.monotonic() + _TIMEOUT_SECONDS
        poll_id = None

        def on_destroy(event):
            if event.widget is root:
                try:
                    if poll_id is not None:
                        root.after_cancel(poll_id)
                finally:
                    query.close()

        def poll():
            nonlocal poll_id
            poll_id = None
            status, result = _STARTED, None
            try:
                status = query.status()
                if status == _STARTED and time.monotonic() < deadline:
                    poll_id = root.after(_POLL_INTERVAL_MS, poll)
                    return
                if status == _COMPLETED:
                    result = query.has_update(family)
            except (OSError, TclError):
                pass
            try:
                root.unbind("<Destroy>", destroy_id)
            finally:
                query.close(finished=status != _STARTED)
            callback(result)

        try:
            destroy_id = root.bind("<Destroy>", on_destroy, add="+")
        except TclError:
            query.close()
            return
        poll()

    root.after_idle(start)


def open_store() -> bool:
    """Open this product in Microsoft Store, falling back to its web listing."""
    try:
        os.startfile(_STORE_URI)
        return True
    except (AttributeError, OSError):
        try:
            return webbrowser.open(_STORE_WEB_URL, new=2)
        except (OSError, webbrowser.Error):
            return False
