import unittest
from types import SimpleNamespace
from unittest import mock

from breakkeeper import store_updates


class StoreUpdateTests(unittest.TestCase):
    def setUp(self):
        self.root = mock.Mock()
        self.query = mock.Mock()
        self.callback = mock.Mock()
        self.family = self.enterContext(mock.patch.object(
            store_updates, "current_package_family_name", return_value="Przerywnik_publisher",
        ))
        self.start_query = self.enterContext(mock.patch.object(
            store_updates, "_StoreUpdateQuery", return_value=self.query,
        ))
        self.enterContext(mock.patch.object(store_updates, "root_window_handle", return_value=42))

    def start_check(self):
        store_updates.check_store_update(self.root, self.callback)
        self.callback.assert_not_called()
        self.start_query.assert_not_called()
        self.root.after_idle.call_args.args[0]()

    def test_waits_in_tk_without_blocking_and_returns_the_result(self):
        for available in (True, False):
            with self.subTest(available=available):
                self.callback.reset_mock()
                self.start_query.reset_mock()
                self.query.close.reset_mock()
                self.query.status.side_effect = [0, 1]
                self.query.has_update.return_value = available
                self.start_check()

                self.start_query.assert_called_once_with(42)
                self.callback.assert_not_called()
                self.root.after.call_args.args[1]()

                self.query.has_update.assert_called_with("Przerywnik_publisher")
                self.callback.assert_called_once_with(available)
                self.query.close.assert_called_once_with(finished=True)

    def test_without_current_package_skips_store_context(self):
        self.family.return_value = None
        self.start_check()
        self.start_query.assert_not_called()
        self.callback.assert_called_once_with(None)

    def test_store_error_delivers_unknown(self):
        self.query.status.return_value = 3  # AsyncStatus::Error
        self.start_check()
        self.callback.assert_called_once_with(None)
        self.query.close.assert_called_once_with(finished=True)
        self.query.has_update.assert_not_called()

    def test_timeout_cancels_and_delivers_unknown(self):
        self.query.status.return_value = 0  # AsyncStatus::Started
        with mock.patch.object(store_updates.time, "monotonic", side_effect=[100, 131]):
            self.start_check()
        self.callback.assert_called_once_with(None)
        self.query.close.assert_called_once_with(finished=False)

    def test_destroy_cancels_tk_poll_and_releases_query(self):
        self.query.status.return_value = 0
        self.start_check()
        destroy = self.root.bind.call_args.args[1]
        destroy(SimpleNamespace(widget=object()))
        self.query.close.assert_not_called()

        destroy(SimpleNamespace(widget=self.root))
        self.root.after_cancel.assert_called_once_with(self.root.after.return_value)
        self.query.close.assert_called_once_with()
        self.callback.assert_not_called()


class StorePackageResultTests(unittest.TestCase):
    def test_counts_only_the_running_package_family(self):
        for name, available in (("Optional_publisher", False), ("PRZERYWNIK_publisher", True)):
            with self.subTest(name=name):
                query = store_updates._StoreUpdateQuery.__new__(store_updates._StoreUpdateQuery)
                query._operation = 1
                query._combase = mock.Mock()
                query._combase.WindowsGetStringRawBuffer.return_value = name
                # Operation -> vector -> size 1 -> update -> package -> ID -> HSTRING
                native_values = [2, 1, 3, 4, 5, 6]
                with mock.patch.object(store_updates, "_get", side_effect=native_values), \
                        mock.patch.object(store_updates, "_com_call") as release:
                    self.assertIs(query.has_update("Przerywnik_publisher"), available)
                query._combase.WindowsDeleteString.assert_called_once_with(6)
                self.assertEqual([call.args[0] for call in release.call_args_list], [5, 4, 3, 2])


class StoreLinkTests(unittest.TestCase):
    def test_opens_product_using_the_store_protocol(self):
        with mock.patch.object(store_updates.os, "startfile", create=True) as launch, \
                mock.patch.object(store_updates.webbrowser, "open") as browser:
            self.assertTrue(store_updates.open_store())
        launch.assert_called_once_with("ms-windows-store://pdp/?ProductId=9MXP09JQBMN9")
        browser.assert_not_called()

    def test_falls_back_to_public_product_listing(self):
        for opened in (True, False):
            with self.subTest(opened=opened), \
                    mock.patch.object(store_updates.os, "startfile", create=True, side_effect=OSError), \
                    mock.patch.object(store_updates.webbrowser, "open", return_value=opened) as browser:
                self.assertIs(store_updates.open_store(), opened)
                browser.assert_called_once_with("https://apps.microsoft.com/detail/9MXP09JQBMN9", new=2)
