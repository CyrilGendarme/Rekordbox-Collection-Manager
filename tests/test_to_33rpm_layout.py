import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QSplitter, QWidget

from src.gui.tabs.to_33rpm_tab import To33RpmFeature


class To33RpmLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.feature = To33RpmFeature()
        self.page = QWidget()
        self.feature._create_widgets(self.page)
        self.page.resize(1400, 1000)
        self.page.show()
        self.app.processEvents()
        self.splitter = self.page.findChild(QSplitter)

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()

    def test_collection_sections_can_be_resized_independently(self):
        self.assertEqual(self.splitter.orientation(), Qt.Orientation.Vertical)
        self.assertEqual(self.splitter.count(), 3)
        self.assertFalse(self.splitter.childrenCollapsible())

        for index in range(3):
            with self.subTest(section=index):
                requested = [150, 150, 150]
                requested[index] = 600
                self.splitter.setSizes(requested)
                self.app.processEvents()
                sizes = self.splitter.sizes()
                self.assertGreater(sizes[index], 500)
                for other in range(3):
                    if other != index:
                        self.assertGreater(sizes[other], 0)
                        self.assertLess(sizes[other], 220)

        self.splitter.moveSplitter(400, 1)
        self.app.processEvents()
        self.assertGreater(self.splitter.sizes()[0], 350)

        self.splitter.moveSplitter(700, 2)
        self.app.processEvents()
        self.assertGreater(self.splitter.sizes()[1], 250)


if __name__ == "__main__":
    unittest.main()
