package shop;

import java.security.GeneralSecurityException;
import javax.crypto.Cipher;

class Secrets {
    Cipher cipher() throws GeneralSecurityException {
        return Cipher.getInstance("DES/ECB/PKCS5Padding");
    }
}
