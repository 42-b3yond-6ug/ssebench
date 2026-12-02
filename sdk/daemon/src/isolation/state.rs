//! What a user can leave behind outside its own directories, and removing it.
//!
//! The images take write access for others away from everything but the
//! sticky temporary directories (images/common/setup-source.sh), so a user
//! without a home of its own can keep files only there, and SysV IPC objects
//! in the kernel. The checks that grade must not find what an earlier check
//! left: a marker file would tell one build from another.

use std::fs;
use std::io;
use std::path::Path;

use super::fs::remove_owned_by_except;

/// The world-writable directories a container has. Each is searched, without
/// following links, for entries of the user.
pub const SHARED_DIRS: [&str; 6] = [
    "/tmp",
    "/var/tmp",
    "/dev/shm",
    "/dev/mqueue",
    "/run/lock",
    "/var/lock",
];

/// Remove the files the user `uid` has in [`SHARED_DIRS`], except below
/// `keep`, and its SysV IPC objects. Its processes must be gone.
pub fn remove_state_of(uid: u32, keep: &[&Path]) -> io::Result<()> {
    for dir in SHARED_DIRS {
        remove_owned_by_except(Path::new(dir), uid, keep)?;
    }
    remove_ipc_of(uid)
}

/// The kinds of SysV IPC object, with the column of the owner's uid and of
/// the creator's uid in their /proc/sysvipc table.
const IPC_TABLES: [(&str, usize, usize); 3] = [
    ("/proc/sysvipc/shm", 7, 9),
    ("/proc/sysvipc/sem", 4, 6),
    ("/proc/sysvipc/msg", 7, 9),
];

/// Remove every shared memory segment, semaphore set and message queue that
/// `uid` owns or created.
pub fn remove_ipc_of(uid: u32) -> io::Result<()> {
    for (table, owner, creator) in IPC_TABLES {
        let text = match fs::read_to_string(table) {
            Ok(text) => text,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e),
        };
        for id in ipc_ids_of(&text, uid, owner, creator) {
            // SAFETY: the calls take an id and a null buffer, which IPC_RMID
            // does not use; an id that is already gone gives EINVAL or EIDRM.
            let rc = unsafe {
                match table {
                    "/proc/sysvipc/shm" => libc::shmctl(id, libc::IPC_RMID, std::ptr::null_mut()),
                    "/proc/sysvipc/sem" => libc::semctl(id, 0, libc::IPC_RMID),
                    _ => libc::msgctl(id, libc::IPC_RMID, std::ptr::null_mut()),
                }
            };
            if rc < 0 {
                let e = io::Error::last_os_error();
                if !matches!(e.raw_os_error(), Some(libc::EINVAL | libc::EIDRM)) {
                    return Err(e);
                }
            }
        }
    }
    Ok(())
}

/// The ids in a /proc/sysvipc table (its second column) of the rows whose
/// owner or creator is `uid`.
fn ipc_ids_of(table: &str, uid: u32, owner: usize, creator: usize) -> Vec<libc::c_int> {
    table
        .lines()
        .skip(1)
        .filter_map(|line| {
            let fields: Vec<&str> = line.split_whitespace().collect();
            let is = |i: usize| fields.get(i).and_then(|f| f.parse::<u32>().ok()) == Some(uid);
            (is(owner) || is(creator))
                .then(|| fields.get(1).and_then(|f| f.parse().ok()))
                .flatten()
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_the_ipc_objects_of_a_user() {
        let shm = "       key      shmid perms       size  cpid  lpid nattch   uid   gid  cuid  cgid\n\
                            0         17   600       1024   10    10      0   999   999   999   999\n\
                            0         18   600       1024   10    10      0     0     0   999   999\n\
                            0         19   600       1024   10    10      0     0     0     0     0\n";
        assert_eq!(ipc_ids_of(shm, 999, 7, 9), vec![17, 18]);
        let sem = "       key      semid perms      nsems   uid   gid  cuid  cgid\n\
                            0          5   600          1   999   999   999   999\n";
        assert_eq!(ipc_ids_of(sem, 999, 4, 6), vec![5]);
        assert!(ipc_ids_of(sem, 1000, 4, 6).is_empty());
    }
}
