- The minimum macOS is now 15 (Sequoia). The 1.1.0 app does not start on macOS 14, because
  its bundled Python needs expat 2.6, which macOS has from 15.0. The app and the install
  scripts now refuse an older version.
