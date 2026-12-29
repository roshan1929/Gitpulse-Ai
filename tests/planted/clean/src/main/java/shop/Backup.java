package shop;

import java.io.IOException;

class Backup {
    void run() throws IOException {
        new ProcessBuilder("tar", "-cf", "backup.tar", "data").start();
    }
}
