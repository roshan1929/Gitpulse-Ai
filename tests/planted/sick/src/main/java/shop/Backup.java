package shop;

import java.io.IOException;

class Backup {
    void run(String folder) throws IOException {
        Runtime.getRuntime().exec("tar -cf backup.tar " + folder);
    }
}
